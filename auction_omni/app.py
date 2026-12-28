"""一条龙应用节点：单节点轮询状态机（读盘 → 决策 → 执行 → 对账）。

为什么是单节点：一条龙按 `round_result.status` 在图里连边，多节点会把
「同一帧里同时像两个阶段」这类 OCR 噪声放大成跳错节点；轮询式单节点每轮
重新截图再分发，天然自愈，也方便把异常巡检插在分发之前。

执行安全（默认只观测）：
  * ``dry_run=True`` 时任何点击都不会发生，只在日志与账本里留「将执行」；
  * 真要点击必须同时满足：决策 committed、点击前重新截图复核价格、
    账本签名未被用过、冷却与尝试次数都允许；
  * 出价确认弹窗默认不点（``allow_confirm_dialog=False``），需要人工打开。
"""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from one_dragon.base.geometry.point import Point
from one_dragon.base.operation.operation_node import operation_node
from one_dragon.base.operation.operation_round_result import OperationRoundResult
from one_dragon.utils.log_utils import log
from zzz_od.application.zzz_application import ZApplication

from . import const
from .bridge import BridgeContext, DecisionServer
from .config import AuctionOmniConfig
from .engine.models import MatchRecord
from .engine.onedragon_vision import build_observation_payload, rows_from_ocr_map
from .intents import IntentLedger, reconcile_balance
from .watchdog import Recovery, classify

if TYPE_CHECKING:
    from zzz_od.context.zzz_context import ZContext


def _now_iso() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


class AuctionOmniApp(ZApplication):
    def __init__(self, ctx: "ZContext", config: AuctionOmniConfig) -> None:
        ZApplication.__init__(self, ctx=ctx, app_id=const.APP_ID, op_name=const.APP_NAME,
                              node_max_retry_times=60)
        self.config: AuctionOmniConfig = config
        self.omni_cfg = config.to_omni()
        self.data_dir = self._resolve_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)

        self.intents = IntentLedger(self.data_dir / "intents.jsonl")
        self.ctx_bridge = BridgeContext(self.omni_cfg,
                                        journal_path=str(self.data_dir / "journal"),
                                        ledger_path=str(self.data_dir / "intents.jsonl"))
        self.ctx_bridge.intents = self.intents
        self._server: Optional[DecisionServer] = None
        self._session_id = f"omni-{int(time.time())}"
        self._match_id = self._session_id
        self.ctx_bridge.guard.start_match(self._match_id)
        self._matches_done = 0
        self._last_phase = ""
        self._last_balance: Optional[int] = None
        self._spend_this_match = 0
        self._started_logged = False
        self._orphans = self.intents.recover()
        if self._orphans:
            log.warning(
                f"[auction_omni] 上次进程留下 {len(self._orphans)} 条未收敛意图，已降级为 orphan，"
                f"读到余额后先对账再出价"
            )

    # ------------------------------------------------------------------ 基础设施
    def _resolve_data_dir(self) -> Path:
        """优先用一条龙的 plugin_data/<APP_ID>/，取不到再退回插件目录。"""
        getter = getattr(self.ctx, "get_plugin_data_dir", None)
        if callable(getter):
            try:
                return Path(getter(const.APP_ID))
            except Exception as exc:  # pragma: no cover
                log.warning(f"[auction_omni] plugin_data 目录不可用，改用插件内 data/：{exc}")
        return Path(__file__).parent / "data"

    def _log_json(self, kind: str, **fields: Any) -> None:
        line = {"ts": _now_iso(), "kind": kind, **fields}
        try:
            with (self.data_dir / "events.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(line, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def _capture(self) -> tuple[Optional[Any], dict[str, Any]]:
        shot = self.ctx.controller.screenshot()
        image = shot[1] if isinstance(shot, tuple) else shot
        if image is None or getattr(image, "size", 0) == 0:
            return None, {}
        ocr_map = self.ctx.ocr.run_ocr(image) or {}
        rows = rows_from_ocr_map(ocr_map)
        payload = build_observation_payload(rows, self.omni_cfg, match_id=self._match_id)
        payload.setdefault("arena", const.canonical_arena(self.config.arena))
        payload.setdefault("risk_profile", self.config.risk_profile)
        payload["user_hard_cap"] = int(self.config.max_final_bid_cap or 0)
        payload["_image_shape"] = tuple(getattr(image, "shape", ())[:2])
        payload["_texts"] = [row.text for row in rows[:60]]
        return image, payload

    def _scale_point(self, rect: tuple[int, int, int, int], shape: tuple[int, ...]) -> Point:
        """把 1080p 基准 ROI 换算到当前画面尺寸的中心点。"""
        x1, y1, x2, y2 = rect
        height = shape[0] if len(shape) > 0 else 1080
        width = shape[1] if len(shape) > 1 else 1920
        sx, sy = width / 1920.0, height / 1080.0
        return Point(int((x1 + x2) / 2 * sx), int((y1 + y2) / 2 * sy))

    def _click(self, point: Point, label: str) -> bool:
        if self.config.dry_run:
            self._log_json("click_skipped", label=label, x=point.x, y=point.y, reason="dry_run")
            log.info(f"[auction_omni] 观测模式：本应点击 {label} @({point.x},{point.y})")
            return False
        try:
            self.ctx.controller.active_window()
            ok = bool(self.ctx.controller.click(point, press_time=0.08))
        except Exception as exc:
            self.ctx_bridge.last_error = f"click_error: {exc}"
            log.warning(f"[auction_omni] 点击 {label} 失败：{exc}")
            return False
        self._log_json("click", label=label, x=point.x, y=point.y, ok=ok)
        return ok

    # ------------------------------------------------------------------ 执行
    def _execute_decision(self, payload: dict[str, Any], result: dict[str, Any]) -> None:
        """终拍出价：复核价格 → 账本幂等 → 守卫 → 点击 → 确认。"""
        ticket = result.get("ticket") or {}
        if not result.get("execute") or str(ticket.get("action") or "") != "bid":
            return
        target = int(ticket.get("target_bid") or 0)
        phase = str(payload.get("phase") or "")
        round_num = int(payload.get("round_num") or 0)
        price_seen = int(payload.get("current_highest") or 0)

        if self.config.verification_required:
            _image, fresh = self._capture()
            observed = int(fresh.get("current_highest") or 0)
            ok, why = self.ctx_bridge.guard.verify_next_bid(price_seen, observed)
            if not ok:
                self._log_json("verify_failed", phase=phase, round_num=round_num, reason=why)
                log.info(f"[auction_omni] 点击前复核失败，改为重新决策：{why}")
                return
            payload = fresh
            price_seen = int(payload.get("current_highest") or 0)

        allowed, record = self.intents.begin("bid", self._match_id, round_num, phase, target, price_seen)
        if not allowed:
            self._log_json("intent_duplicate", intent=record.intent_id, state=record.state)
            log.info(f"[auction_omni] 同一回合同价已登记（{record.intent_id}），跳过重复出价")
            return

        can_click, block_reason = self.ctx_bridge.guard.can_click(f"bid:{target}:{price_seen}")
        if not can_click:
            self.intents.abort(record.intent_id, f"守卫拒绝：{block_reason}")
            self._log_json("guard_block", reason=block_reason, target=target)
            return

        point = self._scale_point(const.ROI_FINAL_ACTION_BAR, tuple(payload.get("_image_shape") or ()))
        clicked = self._click(point, f"bid@{target:,}")
        if clicked:
            self.ctx_bridge.guard.mark_click(f"bid:{target}:{price_seen}")
            self.intents.confirm(record.intent_id, "已点击出价")
            self._spend_this_match += target
        else:
            self.intents.abort(record.intent_id, "未点击（观测模式或点击失败）")
        self._log_json("bid_attempt", target=target, clicked=clicked, intent=record.intent_id,
                       phase=phase, round_num=round_num)

    # ------------------------------------------------------------------ 阶段分发
    def _handle_phase(self, phase: str, payload: dict[str, Any], result: dict[str, Any]) -> OperationRoundResult:
        if phase == "FINAL_BID":
            ticket = result.get("ticket") or {}
            log.info(
                f"[auction_omni] 终拍 action={ticket.get('action')} target={ticket.get('target_bid')} "
                f"walk={ticket.get('walk_away_bid')} highest={payload.get('current_highest')} "
                f"| {ticket.get('reason') or result.get('blocked_reason') or ''}"
            )
            self._execute_decision(payload, result)
            return self.round_wait(status=const.NODE_STATUS["FINAL_BID"], wait=0.5)
        if phase in ("CLUE_BUY", "CLUE_AUCTION"):
            self._log_json("clue", phase=phase, decision=result.get("decision") or {})
            return self.round_wait(status=const.NODE_STATUS.get(phase, phase), wait=0.6)
        if phase == "SETTLEMENT":
            return self._handle_settlement(payload)
        if phase == "LOBBY":
            return self.round_wait(status=const.NODE_STATUS["LOBBY"], wait=1.0)
        return self.round_wait(status=const.NODE_STATUS.get(phase, "等待画面"), wait=0.8)

    def _handle_settlement(self, payload: dict[str, Any]) -> OperationRoundResult:
        balance = payload.get("balance")
        net: Optional[int] = None
        if self._last_balance is not None and balance is not None:
            net = int(balance) - int(self._last_balance)
        self._matches_done += 1
        record = MatchRecord(
            match_id=self._match_id,
            venue=self.omni_cfg.venue,
            strategy=self.omni_cfg.strategy,
            risk=self.omni_cfg.risk,
            agent=self.omni_cfg.agent,
            clue_spend=0,
            final_bid=self._spend_this_match,
            net=(net if net is not None else -self._spend_this_match),
        )
        try:
            self.ctx_bridge.ledger.add(record)
        except Exception as exc:
            log.warning(f"[auction_omni] 记账失败（不影响继续挂机）：{exc}")
        self._log_json("settlement", match_id=self._match_id, net=net,
                       spend=self._spend_this_match, matches=self._matches_done)
        log.info(f"[auction_omni] 第 {self._matches_done} 局结算：净收益 {net}，本局花费 {self._spend_this_match}")
        self._spend_this_match = 0
        self._match_id = f"{self._session_id}-{uuid.uuid4().hex[:6]}"
        self.ctx_bridge.guard.start_match(self._match_id)
        target = self.config.target_matches
        if target > 0 and self._matches_done >= target:
            self._shutdown_bridge()
            return self.round_success(status="达到目标局数")
        return self.round_wait(status=const.NODE_STATUS["SETTLEMENT"], wait=1.5)

    def _shutdown_bridge(self) -> None:
        if self._server is not None:
            self._server.stop()
            self._server = None
        self._log_json("finish", matches=self._matches_done, balance=self._last_balance,
                       intents=self.intents.summary(limit=5))

    # ------------------------------------------------------------------ 主节点
    @operation_node(name="拍卖大亨全能一条龙", is_start_node=True, screenshot_before_round=False)
    def run_loop(self) -> OperationRoundResult:
        if not self._started_logged:
            self._started_logged = True
            if self.config.bridge_enabled:
                self._server = DecisionServer(self.ctx_bridge, port=self.config.bridge_port)
                self._server.start()
            log.info(
                f"[auction_omni] 启动 | 场次={const.ARENA_DISPLAY_NAMES[const.canonical_arena(self.config.arena)]} "
                f"| 策略={self.config.strategy} | 风控={self.config.risk_profile} "
                f"| 点击={'关闭（dry_run）' if self.config.dry_run else '开启'} "
                f"| 桥={'开:' + str(self.config.bridge_port) if self.config.bridge_enabled else '关'} "
                f"| 目标={self.config.target_matches or '无限'} 局"
            )

        if self.ctx_bridge.watchdog.halted:
            self._shutdown_bridge()
            log.warning(f"[auction_omni] 已停手：{self.ctx_bridge.watchdog.halt_reason}")
            return self.round_success(status="异常停手")

        image, payload = self._capture()
        if image is None:
            self.ctx_bridge.watchdog.note_unknown()
            return self.round_wait(status="等待游戏画面", wait=1.2)

        phase = str(payload.get("phase") or "UNKNOWN")
        balance = payload.get("balance")
        if balance is not None:
            if self._last_balance is None:
                self._last_balance = int(balance)
                if self.intents.pending() or self.intents.summary().get("states", {}).get("orphan"):
                    report = self.intents.settle_orphans(max(0, -self.intents.net_of()))
                    self._log_json("orphan_reconcile", **report)
            else:
                report = reconcile_balance(self._last_balance, int(balance), self._spend_this_match)
                if report["verdict"] == "unexpected_spend":
                    self._log_json("ledger_mismatch", **report)
                    self.ctx_bridge.watchdog.note_failure(f"余额异常支出 +{report['delta']}")
                self._last_balance = int(balance)

        verdict = classify(phase, payload.get("_texts") or [],
                           unknown_streak=self.ctx_bridge.watchdog.unknown,
                           balance_missing=balance is None)
        if verdict.recovery is Recovery.WAIT:
            self.ctx_bridge.watchdog.note_unknown()
            return self.round_wait(status=verdict.reason, wait=0.8)
        if verdict.recovery is Recovery.STOP:
            self.ctx_bridge.watchdog.halt(verdict.reason)
            return self.round_wait(status=f"停手：{verdict.reason}", wait=1.0)
        if verdict.recovery is Recovery.BACK_TO_LOBBY:
            self.ctx_bridge.watchdog.note_failure(verdict.reason)
            self._log_json("anomaly", reason=verdict.reason, detail=verdict.detail)
            return self.round_wait(status=f"异常：{verdict.reason}", wait=2.0)

        self.ctx_bridge.watchdog.note_success()
        if phase != self._last_phase:
            self._last_phase = phase
            self._log_json("phase", phase=phase, round_num=payload.get("round_num"), balance=balance)

        result = self.ctx_bridge.bridge.handle(payload) or {}
        return self._handle_phase(phase, payload, result)


__all__ = ["AuctionOmniApp"]
