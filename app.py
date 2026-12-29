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

import hashlib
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


def _as_point(value: Any) -> Optional[Point]:
    """把 (x, y) 或带 .x/.y 的坐标统一成 Point。

    真机 2026-12-29 16:31：`panel.buttons` 给的是 (x, y) 元组，直接喂给
    `_nav_click_point` 会在控制器里炸 `'tuple' object has no attribute 'x'`，
    线索面板因此永远打不开（日志里只剩一条 WARNING，主循环照转）。
    """
    if value is None:
        return None
    if hasattr(value, "x") and hasattr(value, "y"):
        return value
    return Point(int(value[0]), int(value[1]))

from . import const
from . import accounting
from . import bidding
from . import board as board_mod
from . import clues
from . import decision as decision_mod
from . import engine_client as engine_client_mod
from . import guardrail as guardrail_mod
from . import input_helper
from . import agent as agent_mod
from . import lobby as lobby_mod
from . import lobby_flow
from . import nav_flow
from . import opponent_store as opponent_store_mod
from . import panel
from . import policy as policy_mod
from . import probability as probability_mod
from . import recovery as recovery_mod
from . import strategy as strategy_mod
from . import timing
from . import truth as truth_mod
from . import valuation as valuation_mod
from . import vision_gate
from . import viewer
from .bridge import BridgeContext, DecisionServer
from .config import AuctionOmniConfig
from .engine.models import MatchRecord
from .engine.onedragon_vision import build_observation_payload, rows_from_ocr_map
from .engine import onedragon_vision as onedragon_vision_mod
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
        self.truth = truth_mod.TruthLedger(self.data_dir / "truth.jsonl")
        self.ctx_bridge = BridgeContext(self.omni_cfg,
                                        journal_path=str(self.data_dir / "journal"),
                                        ledger_path=str(self.data_dir / "intents.jsonl"))
        self.ctx_bridge.intents = self.intents
        self._server: Optional[DecisionServer] = None
        self._session_id = f"omni-{int(time.time())}"
        self._match_id = self._session_id
        self.ctx_bridge.guard.start_match(self._match_id)
        self._matches_done = 0
        self._consecutive_losses = 0
        self._last_phase = ""
        self._last_balance: Optional[int] = None
        self._spend_this_match = 0
        # 出价与线索分开记：终拍出价是"可以抬价的承诺"，不是既成成本。
        # 真机 2026-12-29 19:51 实证：把 113,515 的出价算进 costs 后，第二次出价
        # 立刻 no_room —— 界面给 5 次出价，实际只用掉 1 次。
        self._bid_this_match = 0
        # 单局状态：这局买过线索的回合号、已出价次数（真局上限 5 次）。
        self._clue_round = -1
        self._bid_attempts = 0
        # 本局已买线索的 kind 列表：同 kind 再买一张的信息增量接近零（见 clues.SAME_KIND_FACTOR）。
        self._bought_clue_kinds: list[str] = []
        self._last_board: Optional[board_mod.BoardSnapshot] = None
        self._last_lobby: Optional[lobby_mod.LobbyState] = None
        self._dash_started_at: float = time.time()
        self._gate = vision_gate.FrameDiffGate()
        #: 连续同帧计数：跳过 / 前置窗口 / 强制重算三态（见 vision_gate.StaleWatch）。
        self._stale = vision_gate.StaleWatch()
        # 导航：从任意界面走到拍卖大亨大厅。跨轮记忆必须放在 NavState 里——
        # "同一个键不要连按""ESC 最多四次"这类约束要活过多轮才有意义。
        self._nav_state = nav_flow.NavState()
        self._last_rows: list[Any] = []
        self._last_shape: tuple[int, ...] = ()
        #: 原生导航在本版本一次就坏（实测 'NoneType' has no attribute 'shape'）——
        #: 坏过就不再试，改为走 ESC 链路，避免每次状态重置都白扔一轮。
        self._goto_broken = False
        #: 兜底试完后的 OCR 快照只记一次（用于事后定位"卡在哪个界面"）
        self._nav_wait_logged = False
        #: 大厅流程的两条同类去重：等按钮/认不出画面，各自只记一次
        self._lobby_wait_logged = False
        #: 本次"大厅停留"里是否已经点过场次。真机三张场次卡同屏时
        #: ``detect_arena`` 只读到 public，若不记住"已点过"，就会每轮都点场次、
        #: 永远走不到「匹配」。
        self._arena_clicked = False
        self._lobby_stuck_logged = False
        # 上一次确认"人在比赛里"的时间。UNKNOWN 只有在这之后 45 s 都没有比赛迹象时
        # 才允许导航——否则一次 OCR 抖动就会在对局中按 ESC，把出价界面按没了。
        self._last_match_phase_at: float = 0.0
        # 对手模型（本会话内累积）；以及可选的插件外算子客户端（默认不建）
        self._opponent = decision_mod.OpponentBook()
        # 对手观测落盘 + 回放：否则每局都从同一个先验出发，"挂 8 小时"与"刚启动"同分。
        self._opponent_store = opponent_store_mod.OpponentStore(
            self.data_dir / "opponents.jsonl"
        )
        replayed = self._opponent_store.replay(self._opponent, limit=2000)
        if replayed:
            log.info(f"[auction_omni] 回放历史对手观测 {replayed} 条（来自 opponents.jsonl）")
        self._engine = None
        if self.config.use_engine:
            self._engine = engine_client_mod.EngineClient(self.config.engine_command or None)
        self._idle_ticks = 0
        self._recovery_seen: set[str] = set()
        self._phase_since: float = time.time()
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

    def _log_json(self, event: str, **fields: Any) -> None:
        # 参数名不叫 kind：调用方常把 kind 当成业务字段传（导航事件就是），
        # 同名会让 Python 直接抛 TypeError，把一次日志变成整条指令失败。
        # 组装交给 nav_flow.event_line，保留键冲突自动加 f_ 前缀。
        line = nav_flow.event_line(event, **fields)
        try:
            with (self.data_dir / "events.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(line, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def _refocus_game_window(self) -> None:
        """把游戏窗口前置，并重置帧对照。

        一条龙在窗口最小化/不在前台时截图返回缓存帧，帧差门控于是永远"没变"，
        角色选择界面就停在那儿不动（真机复现，2026-12-29）。这里调
        ``controller.active_window()``；它内部是 ``game_win.init_win()`` +
        ``active()``，后台模式下 ``active()`` 自身会跳过，不会抢前台。

        任何异常都只记事件、不抛出：抢焦点失败比"直接崩掉整轮"好得多。
        """
        vision_gate.refocus_game_window(
            getattr(self.ctx, "controller", None),
            log_event=self._log_json,
            gate=self._gate,
            streak=self._stale.streak,
        )

    def _capture(
        self, timer: Optional[timing.StageTimer] = None
    ) -> tuple[Optional[Any], dict[str, Any]]:
        """截图 + OCR + 组 payload，顺手把前三段的耗时打到 ``timer`` 上。"""
        shot = self.ctx.controller.screenshot()
        if timer is not None:
            timer.mark("capture")
        image = shot[1] if isinstance(shot, tuple) else shot
        if image is None or getattr(image, "size", 0) == 0:
            return None, {}
        ocr_map = self.ctx.ocr.run_ocr(image) or {}
        if timer is not None:
            timer.mark("ocr")
        rows = rows_from_ocr_map(ocr_map)
        # 导航层要用 OCR 框去点「拍卖大亨 / 前往 / 作战」，所以行要留到本轮结束。
        self._last_rows = rows
        # 一条龙的画面判定（check_and_update_current_screen）要拿图，
        # 用本轮这张，避免它去用 ``last_screenshot``（我们这条链路没写那个属性）。
        self._last_frame = image
        payload = build_observation_payload(rows, self.omni_cfg, match_id=self._match_id)
        payload.setdefault("arena", const.canonical_arena(self.config.arena))
        payload.setdefault("risk_profile", self.config.risk_profile)
        payload["user_hard_cap"] = int(self.config.max_final_bid_cap or 0)
        payload["_image_shape"] = tuple(getattr(image, "shape", ())[:2])
        self._last_shape = payload["_image_shape"]
        payload["_texts"] = [row.text for row in rows[:60]]
        # 余额兜底（真机 2026-12-29 06:41）：右上角读成 ``05234850`` 这种
        # 「前导 0 + 无千分位」形态，ROI 版解析不到 → balance=None → 大厅层
        # 判定"余额不可读"而不点匹配。这里按形状 + 位置从整屏文本里补一次。
        if payload.get("balance") is None:
            fallback = accounting.balance_from_rows(rows)
            if fallback is not None:
                payload["balance"] = fallback
                # 只在数值变化时落：真机一轮刷出 22,470 条同值事件，日志本身成了负载
                if getattr(self, "_balance_logged", None) != fallback:
                    self._balance_logged = fallback
                    self._log_json("balance_fallback", balance=fallback)

        # 倒计时（设计稿 §5.5）：只在 ROI 里找 1~2 位数字，读不到就留空。
        # `parse_final_fields` 明确不解析顶部的环形倒计时（见其注释），这里补上；
        # 语义（这个数字是"本阶段剩余"还是"本回合剩余"）在真局里还没标定，
        # 所以只填字段 + 落日志，是否据此推迟出手由 `timing_gate` 决定（默认关）。
        try:
            countdown = onedragon_vision_mod.countdown_from_rows(
                rows,
                roi=const.ROI_COUNTDOWN,
                image_size=tuple(payload.get("_image_shape") or ())[::-1],
            )
        except Exception:  # pragma: no cover - 感知层任何异常都不许影响出价
            countdown = None
        if countdown is not None:
            payload["countdown_sec"] = countdown
            if payload.get("seconds_left") is None:
                payload["seconds_left"] = countdown

        # 盘面：只在"盘面应该可见"的阶段跑 CV。判据错了也只是少一次读数，
        # 不会把 unknown 当成 0（BoardSnapshot 自己带 confidence）。
        phase = str(payload.get("phase") or "")
        if board_mod.should_read_board(phase):
            grid_rows, grid_cols = board_mod.grid_for_phase(
                phase, self.config.board_rows, self.config.board_cols)
            snap = board_mod.parse_board(
                image,
                const.ROI_BOARD,
                rows=grid_rows,
                cols=grid_cols,
            )
            stats = snap.as_payload()
            payload["board_stats"] = stats
            payload["board_floor_value"] = board_mod.visible_floor_value(
                snap.stats, self.config.room_unit_value
            )
            # 快照对象只挂在 self 上：payload 会被 journal 序列化成 JSON，
            # 塞 dataclass 进去会让整条日志写不出去（静默丢证据）。
            self._last_board = snap
        if timer is not None:
            timer.mark("board")
        if phase == "LOBBY":
            self._last_lobby = lobby_mod.probe_lobby(rows)
            self._arena_cards = lobby_mod.read_arena_cards(rows)
            self._log_arena_cards()
            self._log_lobby_strategy(rows)
        return image, payload

    def _log_arena_cards(self) -> None:
        """三张场次卡只在**内容变化**时落一次（同 C16 节流）。"""
        cards = tuple(getattr(self, "_arena_cards", ()) or ())
        signature = tuple((c.arena, c.fee, c.bankroll) for c in cards)
        if signature == getattr(self, "_arena_sig", None):
            return
        self._arena_sig = signature
        self._log_json(
            "arena_cards",
            cards=[c.as_payload() for c in cards],
            want=const.canonical_arena(self.config.arena),
            found=lobby_mod.pick_arena_card(cards, self.config.arena) is not None,
        )

    def _log_lobby_strategy(self, rows: Any) -> None:
        """M0 角色选择：**只落日志**。

        大厅里会不会出现对手角色名，真局未确认；这里先把"如果读到了会选谁"记下来，
        真局跑一轮后就能从 ``lobby_strategy`` 事件判断该不该接进行为。
        """
        try:
            characters = policy_mod.parse_characters(rows)
            texts_sig = tuple(lobby_mod.row_text(r) for r in (rows or []))[:16]
            # 节流：内容没变就不重复落盘（真机 20,700 条同值 lobby_strategy）
            if texts_sig == getattr(self, "_lobby_strategy_sig", None):
                return
            self._lobby_strategy_sig = texts_sig
            choice = policy_mod.choose_character(
                policy_mod.LobbyContext(
                    venue=const.canonical_arena(self.config.arena),
                    bankroll=float(self._last_balance or 0.0),
                    opponent_characters=characters,
                )
            )
            self._log_json(
                "lobby_strategy",
                characters=list(characters),
                mechanics=policy_mod.mechanics_of(characters),
                # 同桌抬价倾向的先验：M6 的 opponent_aggression 可照它填，也可被实测覆盖。
                aggression_prior=round(policy_mod.aggression_prior(characters), 3),
                pick=choice.as_payload(),
                # 大厅帧的原始 OCR 文本：判断"该不该动作"全靠它，真机排障第一现场。
                texts=list(texts_sig),
            )
        except Exception as exc:  # pragma: no cover - 感知层异常不许影响大厅流程
            self._log_json("lobby_strategy_error", error=str(exc))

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
        # 前台是硬前置：不是前台就先把游戏抬起来。抬不起来就**不点**——
        # 真机 20:14 的 `recovery dismiss_modal 确认` 就是坐标落在了盖在上层的一条龙
        # 窗口上，点中了它自己的「确认」；这种"看起来点了"比不点更危险。
        if not input_helper.is_game_foreground(self.ctx):
            raised = input_helper.force_game_foreground(self.ctx)
            self._log_json("click_raise", label=label, raised=raised)
            if not raised:
                self.ctx_bridge.last_error = "click_blocked_not_foreground"
                self._log_json("click_blocked", label=label, x=point.x, y=point.y,
                               reason="not_foreground")
                return False
        try:
            # 真机教训：前台时用 controller.click（后台 PostMessage）Unity 会忽略，
            # 表现是"光标到按钮上、没有点击音、没反应"。统一走 input_helper。
            ok = input_helper.smart_click_point(
                # prefer_bg_virtual 必须是 False：True 时非前台会走 PostMessage，
                # 对 Unity 恒"返回成功但游戏没反应"，等于把没送达记成点过了。
                self.ctx, point, prefer_bg_virtual=False, press_time=0.2,
                target_label=label,
            )
        except Exception as exc:
            self.ctx_bridge.last_error = f"click_error: {exc}"
            log.warning(f"[auction_omni] 点击 {label} 失败：{exc}")
            return False
        self._log_json("click", label=label, x=point.x, y=point.y, ok=ok)
        return ok

    # ─── 导航：从任意界面走到拍卖大亨 ─────────────────────────────────
    # 这一组方法只做"进入游戏内目标页面"的动作，**从不**碰出价与确认。
    # 因此它们不受 dry_run 拦截：dry_run 的意思是"不花游戏里的钱"，
    # 而不是"不许从大世界走到活动页"——后者会让 dry_run 永远停在未知画面。

    def _nav_suppressed(self) -> bool:
        """对局刚发生过（45 s 内）就不导航：认不出画面可能只是 OCR 抖了一帧。"""
        if not self._last_match_phase_at:
            return False
        return (time.time() - self._last_match_phase_at) < 45.0

    def _current_screen_name(self) -> str:
        """一条龙认出来的画面名（如「大世界-普通」「快捷手册-作战」）；取不到就空串。

        afk 的导航靠它区分"人在大世界"和"人在某个子界面"。取不到不影响主链路：
        ``nav_flow.decide`` 在空串时只走与画面无关的分支（OCR 关键词判定）。
        """
        refresh = getattr(self, "check_and_update_current_screen", None)
        if not callable(refresh):
            return ""
        try:
            frame = getattr(self, "_last_frame", None)
            name = refresh(frame) if frame is not None else refresh()
        except Exception as exc:
            log.debug(f"[auction_omni] 画面识别失败：{exc}")
            return ""
        return str(name or "")

    def _run_nav(
        self, phase: str, texts: list[str]
    ) -> Optional[OperationRoundResult]:
        action, self._nav_state = nav_flow.decide(
            phase, texts, self._nav_state, screen=self._current_screen_name()
        )
        if action.kind is not nav_flow.NavKind.WAIT:
            # 只要还能动，就允许下次卡住时再记一份快照（不然只有第一次有效）
            self._nav_wait_logged = False
        self._log_json(
            "nav",
            nav_kind=action.kind.value,
            label=action.label,
            phase=phase,
            texts=[str(t) for t in (texts or [])[:12]],
        )
        log.info(f"[auction_omni] 导航 | {action.label}")

        if action.kind is nav_flow.NavKind.DONE:
            self._nav_state = nav_flow.NavState()
            return self.round_success(status="已到达拍卖大亨大厅", wait=0.6)
        if action.kind is nav_flow.NavKind.HAND_OVER:
            return None
        # 任何导航动作执行前都先把游戏顶到前台：19:24 真机里一条龙窗口被抬到最上层后，
        # 原生导航与 F2 全部"未命中"——其实是键鼠事件被前台的一条龙吃掉了。
        if action.kind is not nav_flow.NavKind.WAIT:
            try:
                if not input_helper.is_game_foreground(self.ctx):
                    input_helper.force_game_foreground(self.ctx)
            except Exception:
                log.debug("[auction_omni] 前置前台化失败", exc_info=True)
        if action.kind is nav_flow.NavKind.WAIT:
            # 兜底全试完只等：这一帧的 OCR 文本只记一次（每帧都记会把 events.jsonl 刷爆），
            # 但必须留一份——否则"卡住了"这句话在事后完全无法定位是在哪个界面。
            if not self._nav_wait_logged:
                self._nav_wait_logged = True
                self._log_json(
                    "nav_stuck",
                    phase=phase,
                    texts=[str(getattr(r, "text", "") or "") for r in (self._last_rows or [])[:16]],
                )
                log.warning(f"[auction_omni] 导航兜底全部试完，停在 {phase}：已把当帧 OCR 文本写入 nav_stuck")
            return self.round_wait(status=action.label, wait=action.wait)
        if action.kind is nav_flow.NavKind.TAP_KEY:
            ok = self._tap_key(action.key)
            return self.round_wait(status=f"{action.label}（{'成功' if ok else '按键失败'}）",
                                   wait=action.wait)
        if action.kind is nav_flow.NavKind.GOTO_SCREEN:
            if getattr(self, "_goto_broken", False):
                ok = self._tap_key("esc")
                return self.round_wait(
                    status=f"原生导航不可用，改按 ESC（{'成功' if ok else '失败'}）", wait=1.0
                )
            return self._nav_goto(action)
        if action.kind is nav_flow.NavKind.BACK_TO_WORLD:
            self._nav_back_to_world()
            return self.round_wait(status=action.label, wait=action.wait)
        return self._nav_click(action)

    def _nav_click(self, action: nav_flow.NavAction) -> OperationRoundResult:
        """先点 OCR 命中的文字框；没命中才退回 1080p 兜底矩形。

        泛化入口（``require_anchor`` 非空，如「前往」）必须挨着锚点文字才算数：
        活动页与手册页都有一排「前往」，随便点一个会把人带去别的界面（老版本是丽都城募）。
        因此"找不到锚点就不点"，退回大世界重走链路——宁可多走一步，不要点错一步。
        """
        if action.require_anchor:
            hit = nav_flow.plan_text_point_near(
                self._last_rows, action.texts, action.require_anchor, action.anchor_max_dy
            )
            if hit is None:
                self._log_json(
                    "nav_no_anchor",
                    want=list(action.texts),
                    anchor=action.require_anchor,
                    phase=str(getattr(self, "_last_phase", "") or ""),
                    texts=[str(getattr(r, "text", "") or "") for r in (self._last_rows or [])[:16]],
                )
                log.warning(
                    f"[auction_omni] 画面里没有挨着「{action.require_anchor}」的入口，退回大世界重走"
                )
                self._nav_back_to_world()
                return self.round_wait(
                    status=f"没找到「{action.require_anchor}」入口，退回大世界重走", wait=1.2
                )
        else:
            hit = nav_flow.plan_text_point(self._last_rows, action.texts)
        point: Any
        if hit is not None:
            point = Point(hit[0], hit[1])
            source = "ocr"
        elif action.area and action.area in nav_flow.NAV_AREAS and self._last_shape:
            point = self._scale_point(nav_flow.NAV_AREAS[action.area], self._last_shape)
            source = f"area:{action.area}"
        else:
            # 两种都拿不到就**不点**：未标定坐标点下去可能正中"确认出价"
            return self.round_wait(
                status=f"{action.label}：找不到入口（OCR 未命中，且无兜底坐标）", wait=1.2
            )
        ok = self._nav_click_point(point, action.label, source=source)
        note = str(getattr(self, "_nav_click_note", "") or "")
        head = "已点" if ok else "点击报错"
        return self.round_wait(
            status=f"{action.label}（{head} {note}）".replace(" ）", "）"), wait=action.wait
        )

    def _frame_sig(self) -> str:
        """当前窗口截图的短指纹；拿不到就空串（探针不能把导航搞挂）。"""
        try:
            shot = self.ctx.controller.screenshot()
            img = shot[1] if isinstance(shot, tuple) and len(shot) > 1 else shot
            raw = img.tobytes() if hasattr(img, "tobytes") else bytes(img)
            return hashlib.md5(raw).hexdigest()[:12]
        except Exception as exc:
            log.debug(f"[auction_omni] 取帧指纹失败：{exc}")
            return ""

    def _save_nav_snapshot(self, tag: str, point: Any) -> str:
        """把「点在哪里」画成十字存一张 PNG（≤8 张/轮），让人肉眼核对坐标。"""
        shots = int(getattr(self, "_nav_shots", 0) or 0)
        if shots >= 8:
            return ""
        try:
            import cv2

            shot = self.ctx.controller.screenshot()
            img = shot[1] if isinstance(shot, tuple) and len(shot) > 1 else shot
            canvas = img.copy() if hasattr(img, "copy") else img
            # 文件名与图上文字都必须是 ASCII：Windows 下 cv2.imwrite 对非 ASCII 路径
            # 会返回 True 而文件并不存在，cv2.putText 也画不出中文（会变成一串 ?）。
            safe = "".join(
                ch for ch in str(tag or "") if ch.isascii() and ch not in '\\/:*?"<>| '
            ) or "click"
            try:
                cv2.drawMarker(
                    canvas,
                    (int(getattr(point, "x", 0)), int(getattr(point, "y", 0))),
                    (0, 0, 255),
                    cv2.MARKER_CROSS,
                    48,
                    3,
                )
                cv2.putText(
                    canvas,
                    f"{safe} @({int(getattr(point, 'x', 0))},{int(getattr(point, 'y', 0))})",
                    (12, 44),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.9,
                    (0, 0, 255),
                    2,
                )
            except Exception:
                pass
            out_dir = Path(self.data_dir) / "nav_snapshots"
            out_dir.mkdir(parents=True, exist_ok=True)
            path = out_dir / f"{time.strftime('%H%M%S')}-{shots + 1}-{safe}.png"
            if not cv2.imwrite(str(path), canvas) or not path.exists():
                return ""
            self._nav_shots = shots + 1
            return str(path)
        except Exception as exc:
            log.debug(f"[auction_omni] 存导航截图失败：{exc}")
            return ""

    def _nav_click_point(self, point: Any, label: str, *, source: str) -> bool:
        """点一下，然后用「点击前后帧指纹是否变化」回答"这一下到底有没有生效"。

        真机上出现过：日志写着「已点」，人眼看着游戏没有任何反应。仅凭
        ``controller.click`` 的返回值分不清"点到了"和"点生效了"，所以这里
        自己取证——画面没变就顺手存一张带十字的截图，人能直接看到点在哪。
        """
        x, y = int(getattr(point, "x", 0)), int(getattr(point, "y", 0))
        # (0,0) 不是坐标，是"没取到坐标"的默认值。真机 20:12「已有线索-继续」
        # 就带着 (0,0) 点到了屏幕左上角，然后整局卡在线索页。
        if x <= 0 or y <= 0:
            self._nav_click_note = f"@({x},{y}) 坐标无效"
            self._log_json("click_nav_rejected", label=label, source=source, x=x, y=y,
                           reason="zero_point")
            return False
        if not input_helper.is_game_foreground(self.ctx):
            raised = input_helper.force_game_foreground(self.ctx)
            if not raised:
                self._nav_click_note = f"@({x},{y}) 非前台，未点击"
                self._log_json("click_nav_rejected", label=label, source=source, x=x, y=y,
                               reason="not_foreground")
                return False
        before = self._frame_sig()
        try:
            # 与出价点击同一条输入通路：Unity 在前台时会忽略后台 PostMessage，
            # 只写 1 行"已点"日志而不走前台点击，就是把"没送达"记成"点过了"。
            ok = input_helper.smart_click_point(
                self.ctx, point, prefer_bg_virtual=False, press_time=0.2,
                target_label=label,
            )
        except Exception as exc:
            self.ctx_bridge.last_error = f"nav_click_error: {exc}"
            log.warning(f"[auction_omni] 导航点击 {label} 失败：{exc}")
            self._nav_click_note = f"@({x},{y}) 抛异常"
            self._log_json("click_nav", label=label, source=source, x=x, y=y,
                           ok=False, error=str(exc))
            return False
        time.sleep(const.CLICK_SETTLE_SEC)
        after = self._frame_sig()
        effect = bool(before and after and before != after)
        snap = "" if effect else self._save_nav_snapshot(f"{label}-{source}".replace("/", "_"), point)
        self._nav_click_note = f"@({x},{y}) 画面{'变了' if effect else '没变'}"
        if snap:
            self._nav_click_note += f" 截图={Path(snap).name}"
        self._log_json("click_nav", label=label, source=source, x=x, y=y, ok=ok,
                       effect=effect, before=before, after=after,
                       mode=input_helper.LAST_CLICK_MODE,
                       dry_run=self.config.dry_run, snapshot=snap)
        return ok

    def _tap_key(self, key: str) -> bool:
        """按键：后台虚拟手柄 → 前台 btn_press → keyboard_controller（见 input_helper）。"""
        ok = input_helper.smart_tap_key(
            self.ctx, key, prefer_bg_virtual=False, press_time=0.08
        )
        self._log_json("nav_key", key=key, ok=bool(ok))
        if not ok:
            log.warning(f"[auction_omni] 按键 {key} 失败")
        return bool(ok)

    def _nav_goto(self, action: nav_flow.NavAction) -> OperationRoundResult:
        goto = getattr(self, "round_by_goto_screen", None)
        if not callable(goto):
            self._log_json("nav_goto", screen=action.screen, ok=False,
                           reason="本版本没有 round_by_goto_screen")
            return self.round_wait(status="无原生导航，改用 ESC 链路", wait=0.6)
        # 先自己截一张再交给原生导航：真机实测 last_screenshot 在这一轮还没产生，
        # 传 None 进去会让对方在取 shape 时抛 'NoneType' object has no attribute 'shape'。
        try:
            _, screen = self.ctx.controller.screenshot()
        except Exception as exc:
            self._log_json("nav_shot", ok=False, error=str(exc))
            return self.round_wait(status="导航前截图失败，重试", wait=1.0)
        if screen is None:
            self._log_json("nav_shot", ok=False, reason="screen_is_none")
            return self.round_wait(status="导航前截图为空（游戏窗口可能被遮挡），重试", wait=1.0)
        try:
            result = goto(screen=screen, screen_name=action.screen)
        except Exception as exc:
            # 失败可重试，不能一次就永久停用：实测这种异常多来自截图内容，
            # 下一轮换一张就可能成功。
            self._goto_failures = getattr(self, "_goto_failures", 0) + 1
            self._log_json("nav_goto", screen=action.screen, ok=False,
                           error=str(exc), failures=self._goto_failures)
            if self._goto_failures >= 3:
                self._goto_broken = True
                return self.round_wait(
                    status=f"原生导航连续失败 3 次：{exc}（本次运行改用 ESC 链路）", wait=1.0)
            return self.round_wait(status=f"原生导航失败：{exc}（第 {self._goto_failures} 次，稍后重试）", wait=1.0)
        if getattr(result, "is_success", False) or getattr(result, "is_wait", False):
            return self.round_wait(status=f"原生导航：{action.screen}", wait=action.wait)
        self._log_json("nav_goto", screen=action.screen, ok=False, reason="导航未命中目标画面")
        return self.round_wait(status=f"原生导航未命中 {action.screen}", wait=0.8)

    def _nav_back_to_world(self) -> None:
        try:
            from zzz_od.operation.back_to_normal_world import BackToNormalWorld

            BackToNormalWorld(self.ctx, timeout_seconds=20).execute()
            self._log_json("nav_back_to_world", ok=True)
        except Exception as exc:
            self._log_json("nav_back_to_world", ok=False, error=str(exc))
            log.warning(f"[auction_omni] 返回大世界失败：{exc}")

    # 恢复动作 → 点击目标（1080p 基准 ROI）。没有列进来的动作只记录不点击：
    # 未标定的坐标点下去，可能正中"确认出价"。
    _RECOVERY_ROIS = {
        recovery_mod.Recovery.DISMISS_MODAL: const.ROOM_ERROR_MODAL_BTN,
        recovery_mod.Recovery.CLOSE_OVERLAY: const.ROI_OVERLAY_CENTER,
        recovery_mod.Recovery.RETURN_LOBBY: const.ROI_RETURN_LOBBY_BTN,
    }

    def _handle_recovery(self, plan: recovery_mod.RecoveryPlan, payload: dict[str, Any]) -> None:
        """执行一个恢复动作。同一 key 只做一次，防止对着弹窗连点。"""
        if plan.key in self._recovery_seen:
            return
        self._recovery_seen.add(plan.key)
        self._log_json("recovery", **plan.as_payload())
        roi = self._RECOVERY_ROIS.get(plan.action)
        if roi is None:
            log.info(f"[auction_omni] 恢复动作 {plan.action.value} 无标定坐标，仅记录")
            return
        if not self.config.auto_recovery:
            log.info(f"[auction_omni] 恢复动作 {plan.action.value} 已记录（auto_recovery 关闭，不点击）")
            return
        point = self._scale_point(roi, tuple(payload.get("_image_shape") or ()))
        ok = self._click(point, f"recovery:{plan.action.value}")
        self._log_json("recovery_click", action=plan.action.value, ok=ok)

    # ------------------------------------------------------------------ 执行
    _REVEALED_CELLS = (board_mod.CELL_REVEALED, board_mod.CELL_GOLD, board_mod.CELL_PURPLE)

    def _plan_final(self, payload: dict[str, Any]) -> Optional[strategy_mod.BidPlan]:
        """用"估值上下界 + 可信度权重"独立算一版出价，再去和引擎对齐。"""
        board = self._last_board
        if board is None:
            return None
        cells = sum(1 for row in board.cells for cell in row if cell in self._REVEALED_CELLS)
        if cells <= 0:
            return None
        bounds = valuation_mod.estimate(cells)
        if bounds is None:
            return None
        lo, hi = self.truth.shrink(bounds.lo, bounds.hi, "final_value")
        arena = const.canonical_arena(self.config.arena)
        # 观测载荷里是 remaining_bids（剩余可出价次数），不是 rounds_left；
        # 取不到就按 1 轮算——那是"当作最后一手"，宁可一次顶到走开价也不磨蹭到超时。
        remaining = payload.get("remaining_bids")
        if remaining is None:
            remaining = payload.get("rounds_left")
        step = int(const.ARENA_BID_STEPS.get(arena, 20_000))
        highest = int(payload.get("current_highest") or 0)
        plan = strategy_mod.plan_final_bid(
            hi=hi,
            lo=lo,
            current_highest=highest,
            step=step,
            remaining_rounds=max(1, int(remaining or 1)),
            cost_so_far=self._spend_this_match,
            budget=int(payload.get("balance") or self._last_balance or 0),
            style=self.config.final_style,
            risk=self.config.risk_profile,
            min_profit=self.config.min_profit,
        )
        self.truth.record(truth_mod.Prediction(self._match_id, "final_value", float(bounds.mid)))
        self._log_json("final_plan", **plan.as_payload(), cells=cells,
                       bounds=bounds.as_payload(), value_range=[lo, hi])

        # 盒值分布：粗粒度（只知已亮格数，不知每件身份）也要给一个「赚的概率」。
        # 一次算好，后面的价格模型否决与期望收益出价共用同一份分布。
        dist = None
        if self.config.use_price_model or self.config.bid_optimizer:
            try:
                # 粗粒度：已亮格数当作"盒里已经占掉的格"，剩余未知件按分布抽样。
                dist = probability_mod.simulate(
                    extra_cells=cells,
                    sims=1200,
                    seed=(cells * 7919) % 100_000,
                )
            except Exception as exc:  # 预测层坏掉不该拖垮出价
                self._log_json("price_model_error", error=str(exc))

        # 这一栏只记录 + 可选否决；`min_win_prob` 默认 0，等于不否决。
        if dist is not None and self.config.use_price_model and plan.is_bid:
            p_win = dist.prob_at_least(float(plan.target))
            self._log_json(
                "price_model",
                **dist.summary(),
                target=plan.target,
                p_win=round(p_win, 4),
                min_win_prob=self.config.min_win_prob,
                mode="coarse",
            )
            if self.config.min_win_prob > 0 and p_win < self.config.min_win_prob:
                self._log_json("final_veto", source="price_model", p_win=round(p_win, 4))
                log.info(f"[auction_omni] 分布否决出价：p_win={p_win:.2f} < {self.config.min_win_prob}")
                return None

        if dist is None or not plan.is_bid:
            return plan

        # 对手模型：只在"领先者不是自己"时记样本，避免把自己的出价当对手。
        if payload.get("leader_is_self") is False and highest > 0:
            ref_value = float(dist.mean)
            self._opponent.observe(highest, ref_value, int(remaining or 0))
            self._opponent_store.append(
                opponent_store_mod.Observation(
                    ts=_now_iso(),
                    arena=const.canonical_arena(self.config.arena),
                    remaining=int(remaining or 0),
                    rival_top=int(highest),
                    ref_value=ref_value,
                    match_id=self._match_id,
                )
            )

        # 决策层：在 [底价, 当前计划] 上最大化 P_win·(E[V] − b)。只降不升。
        # §5.2 共同价值：赢下拍卖本身就说明自己估高了，可选择性收紧目标价（默认 k=0 关）。
        ceiling = None
        shrinkage = self.config.common_value_shrinkage
        if shrinkage > 0:
            try:
                ceiling = decision_mod.winner_curse_value(dist, shrinkage=shrinkage)
                capped = int(min(plan.target, ceiling))
                self._log_json(
                    "common_value_cap",
                    shrinkage=round(shrinkage, 3),
                    ceiling=int(round(ceiling)),
                    target_before=int(plan.target),
                    target_after=capped,
                )
                if capped < plan.target:
                    plan.evidence["common_value"] = {
                        "ceiling": int(round(ceiling)), "k": round(shrinkage, 3)
                    }
                    plan.target = capped
                    plan.reason = f"{plan.reason}；共同价值上限 {int(round(ceiling)):,}"
            except Exception as exc:  # 估不出来就当没开，不许因此不出价
                self._log_json("common_value_error", error=str(exc))

        if self.config.bid_optimizer:
            try:
                advice = decision_mod.optimal_bid(
                    dist,
                    self._opponent,
                    cap=int(plan.target),
                    remaining=int(remaining) if remaining is not None else None,
                    step=step,
                    start_bid=max(step, step),
                    min_profit=self.config.bid_optimizer_min_profit,
                    value=ceiling,
                )
                self._log_json("bid_optimizer", highest=highest, **advice.summary())
                if advice.bid and advice.bid > highest and advice.bid < plan.target:
                    plan.evidence["optimizer"] = advice.summary()
                    plan.target = int(advice.bid)
                    plan.reason = f"{plan.reason}；期望收益最优 {advice.bid:,}"
            except Exception as exc:  # 决策层坏掉同样只降级、不阻塞
                self._log_json("bid_optimizer_error", error=str(exc))

        # 插件外算子（默认关）：算出更好的价就采纳，算不出来就用本进程的结果。
        if self._engine is not None:
            res = self._engine.request("advise", {
                "cap": int(plan.target),
                "remaining": remaining,
                "step": step,
                "start_bid": step,
                "extra_cells": cells,
                "sims": 1500,
            })
            if res and (res.get("advice") or {}).get("bid"):
                ext = int(res["advice"]["bid"])
                self._log_json("engine_advise", bid=ext, cap=int(plan.target),
                               expected_profit=res["advice"].get("expected_profit"))
                if highest < ext < plan.target:
                    plan.target = ext
                    plan.reason = f"{plan.reason}；外部算子 {ext:,}"

        # 护栏（默认关）：四道硬规则任一不过，这一手就不出。只降不升，且只否决不抬价。
        if self.config.guardrail:
            try:
                raw_clues = payload.get("clues") or ()
                confidence = guardrail_mod.parse_confidence(
                    payload, len(raw_clues) if isinstance(raw_clues, (list, tuple)) else 0
                )
                # 「银行」不再只认 payload["bank"]：外部算子没给时退到大堂余额/上次余额，
                # 否则 max_loss_ratio 开着也永远命中不了（bank=0 时 R2 直接跳过）。
                bank, bank_src = guardrail_mod.resolve_bank(payload, self._last_balance)
                verdict = guardrail_mod.check(
                    bid=int(plan.target),
                    dist=dist,
                    cap=int(plan.target),
                    p_win=dist.prob_at_least(plan.target),
                    bank=bank,
                    max_loss_ratio=self.config.max_loss_ratio,
                    confidence=confidence,
                    min_confidence=self.config.min_confidence,
                    premium_weight=self.config.premium_weight,
                    value_floor_margin=self.config.value_floor_margin,
                )
                if not verdict.allowed:
                    self._log_json("bid_guardrail", **verdict.summary(), target=int(plan.target),
                                   bank=bank, bank_src=bank_src)
                    log.info(f"[auction_omni] 护栏否决：{','.join(verdict.reasons)}")
                    return None
                self._log_json(
                    "bid_guardrail",
                    allowed=True,
                    confidence=round(confidence, 3),
                    net=round(verdict.detail.get("net", 0.0)),
                    target=int(plan.target),
                    bank=bank,
                    bank_src=bank_src,
                )
            except Exception as exc:  # 护栏自己坏掉也只降级，不阻塞
                self._log_json("bid_guardrail_error", error=str(exc))
        return plan

    def _execute_decision(
        self, payload: dict[str, Any], result: dict[str, Any], *, arbitrate: bool = True
    ) -> None:
        """终拍出价：复核价格 → 账本幂等 → 守卫 → 点击 → 确认。

        ``arbitrate=False`` 只给降级出价用：那条路的价是自己按估值下沿算的，
        再让"策略版"去否决它就会把降级出价永远否掉（策略版在低置信时恒 hold）。
        """
        ticket = result.get("ticket") or {}
        if not result.get("execute") or str(ticket.get("action") or "") != "bid":
            return
        target = int(ticket.get("target_bid") or 0)
        phase = str(payload.get("phase") or "")
        round_num = int(payload.get("round_num") or 0)
        price_seen = int(payload.get("current_highest") or 0)

        # ① 阶段守卫（C13）：所有出价只允许发生在终拍。原来 `phase` 只进日志与 intent
        #    签名，阶段推进后这一击仍会落在固定 ROI 中心——结算页/线索页那是别的按钮。
        if phase and phase != "FINAL_BID":
            self._log_json("bid_phase_guard", expect="FINAL_BID", actual=phase, ok=False)
            return
        # ② 领先不再自抬（C09）：`leading` 读得到却全仓没人用，等于自己给自己加价。
        if payload.get("leading") is True:
            self._log_json("bid_hold_leading", my_bid=target, highest=price_seen,
                           phase=phase, round_num=round_num)
            return
        # ③ 次数预算（C08）：界面给的「可出价次数」用完就停，别再按内存计数硬冲。
        remaining = payload.get("remaining_bids")
        if remaining is not None:
            try:
                if int(remaining) <= 0:
                    self._log_json("bid_budget_exhausted", phase=phase,
                                   ui_remaining=int(remaining), memory=self._bid_attempts)
                    return
            except (TypeError, ValueError):
                pass

        # M6 降级规则（docs/09 §1）：只用本地真实可得的输入——连续亏损、余额、入场费。
        # 感知置信度/信念熵/对手激进度还没接进这条路径，所以不传（默认值不触发），
        # 而不是拿一个编出来的数去骗自己。
        degrade = policy_mod.degrade(
            consecutive_losses=self._consecutive_losses,
            balance=self._last_balance,
            entry_fee=policy_mod.ENTRY_FEE.get(const.canonical_arena(self.config.arena)),
        )
        if degrade.action != policy_mod.DegradeAction.KEEP:
            self._log_json("degrade", **degrade.as_payload(), target=target, phase=phase,
                           balance=self._last_balance, losses=self._consecutive_losses)
        if degrade.blocks_bid:
            log.info(f"[auction_omni] 降级规则停手：{','.join(degrade.reasons)}")
            return

        # 双源仲裁：插件自己按上下界算一版，与引擎的票取小；任一源说"不该出"就停。
        # 取小而不是取大——多花的每一枚硬币都由挂机时长支付。
        if self.config.arbitrate_final and arbitrate:
            plan = self._plan_final(payload)
            if plan is not None:
                arena = const.canonical_arena(self.config.arena)
                floor = price_seen + int(const.ARENA_BID_STEPS.get(arena, 1))
                if not plan.is_bid:
                    self._log_json("final_veto", source="strategy", **plan.as_payload())
                    log.info(f"[auction_omni] 策略否决出价：{plan.reason}")
                    return
                capped = min(target, plan.target)
                if capped < floor:
                    self._log_json("final_veto", source="agreement", floor=floor,
                                   engine=target, plan=plan.target, reason=plan.reason)
                    log.info(f"[auction_omni] 两版出价低于最低一口 {floor:,}，本回合作罢")
                    return
                if capped != target:
                    self._log_json("final_capped", engine=target, strategy=plan.target, used=capped)
                target = capped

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

        # §5.5 出手时机：倒计时还宽就先不出手，下一轮重评。
        # 必须放在 `intents.begin` 之前——否则每推迟一轮都会留下一条没被消费的意图，
        # 对账时会被当成"未收敛意图"，把真实的账目噪声引进来。
        if self.config.timing_gate:
            seconds_left = payload.get("seconds_left")
            if seconds_left is None:
                seconds_left = payload.get("countdown_sec")
            if not policy_mod.should_fire(
                seconds_left,
                latency_buffer=self.config.latency_buffer_s,
                epsilon=self.config.timing_epsilon_s,
            ):
                self._log_json(
                    "timing_defer",
                    phase=phase,
                    round_num=round_num,
                    target=target,
                    seconds_left=seconds_left,
                )
                log.info(f"[auction_omni] 倒计时还剩 {seconds_left}s，本轮不出手（§5.5）")
                return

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
            # 出价单独累计：终拍里抬价不是再花一份钱，把它算进 costs 会让第二次出价
            # 永远 no_room（真机 2026-12-29 19:51）。
            self._bid_this_match = int(getattr(self, "_bid_this_match", 0)) + target
            self._last_bid = target
        else:
            self.intents.abort(record.intent_id, "未点击（观测模式或点击失败）")
        self._log_json("bid_attempt", target=target, clicked=clicked, intent=record.intent_id,
                       phase=phase, round_num=round_num,
                       clue_spend=int(self._spend_this_match),
                       bid_spend=int(getattr(self, "_bid_this_match", 0)))

    # ------------------------------------------------------------------ 阶段分发
    def _buy_clue(self, payload: dict[str, Any], phase: str) -> bool:
        """买一张线索（每回合限 1 张）。

        真局规则：个人线索每回合 3 选 1，买了立刻扣费，已买/已公示的不再进候选池，
        所以这是单向的信息投资 —— 价格上限必须硬（``clue_max_price``），
        挑最便宜的那张，价格读不到就不买（不猜）。
        """
        if not self.config.clue_auto_buy:
            return False
        round_num = int(payload.get("round_num") or 0)
        rows = self._last_rows or ()
        # 线索面板的"已领取"态：屏幕上有「已有线索 / 继续」而没有可买的卡。
        # 2026-12-29 19:33 真机：脚本在这个画面上只会反复记 clue_none，
        # 因为线索卡只在"3 选 1"那一屏出现，不点「继续」就永远推进不到出价回合。
        if panel.buttons(rows, ("已有线索",)) and not panel.buttons(rows, ("竞价",)):
            if getattr(self, "_clue_advanced_round", -1) != round_num:
                # buttons() 返回 Button 列表（不是坐标）。旧写法 `point[0].point`
                # 取到的 Button 若没有坐标就是 (0,0)，于是点到了屏幕左上角。
                candidates = [b for b in panel.buttons(rows, ("继续",)) if b.x > 0 and b.y > 0]
                if candidates:
                    target = candidates[-1]
                    # Button.point 是 `_center()` 返回的**元组**，而 _nav_click_point 读
                    # `.x/.y` 属性 —— 直接传 point 会变成 (0,0)（真机 20:22 又踩一次）。
                    clicked = self._nav_click_point(
                        Point(int(target.x), int(target.y)),
                        "线索已到手：点「继续」进入出价", source="clue:continue",
                    )
                    self._clue_advanced_round = round_num
                    self._log_json("clue_continue", phase=phase, round_num=round_num,
                                   clicked=clicked, point=(target.x, target.y))
                    return clicked
            return False
        if round_num and getattr(self, "_clue_round", -1) == round_num:
            return False
        price_per_score = int(getattr(self.config, "clue_price_per_score", 0) or 0)
        cards = panel.clue_cards(rows)
        # 面板已经打开时（看得见「竞价」按钮）**不要**再去点入口：
        # 真机 16:34 那次把标题「线索拍卖」误当入口点到 (1117,60)，每轮白点一次。
        entry = () if cards else panel.buttons(rows, ("线索购买",))
        action, payload = clues.plan_clue_action(
            cards,
            entry[0].point if entry else None,
            round_num=round_num,
            panel_round=int(getattr(self, "_clue_panel_round", -1)),
            max_price=int(self.config.clue_max_price),
            price_per_score=price_per_score,
            bought_kinds=self._bought_clue_kinds,
        )
        if action == "open":
            point = _as_point(payload)
            opened = self._nav_click_point(point, "线索购买：打开面板", source="clue:open")
            self._clue_panel_round = round_num
            self._log_json("clue_open", phase=phase, round_num=round_num,
                           point=(int(point.x), int(point.y)) if point else None, clicked=opened)
            return False
        card = payload if action == "buy" else None
        if card is None:
            self._log_json("clue_none", phase=phase, round_num=round_num,
                           texts=[lobby_mod.row_text(r) for r in rows][:14],
                           cards=[{"score": c.get("score"), "price": c.get("price"),
                                   "kind": clues.clue_kind(c.get("text", ""))}
                                  for c in cards][:6],
                           price_per_score=price_per_score,
                           clue_max_price=int(self.config.clue_max_price))
            return False
        price = card.get("price")
        if not bidding.should_buy_clue(
            price=price, max_price=int(self.config.clue_max_price), bought=0, limit=1
        ):
            self._log_json("clue_skip", phase=phase, round_num=round_num,
                           price=price, max_price=int(self.config.clue_max_price))
            return False
        point = Point(int(card["point"][0]), int(card["point"][1]))
        ok = self._nav_click_point(point, f"线索购买@{int(price):,}", source="clue:buy")
        self._log_json("clue_buy", phase=phase, round_num=round_num, price=price,
                       point=card.get("point"), clicked=ok, kind=card.get("kind"),
                       value_cap=card.get("value_cap"), score=card.get("score"),
                       price_per_score=price_per_score)
        if ok:
            self._clue_round = round_num
            self._spend_this_match += int(price or 0)
            kind = card.get("kind")
            if kind and kind not in self._bought_clue_kinds:
                self._bought_clue_kinds.append(str(kind))
        return ok

    def _degraded_bid(self, payload: dict[str, Any], result: dict[str, Any]) -> None:
        """低置信度时的保底出价：估值下沿 × 折扣 − 已花成本。

        只在引擎给 hold 时生效；走的是与正常出价完全相同的护栏链路
        （``_execute_decision`` 的 intents / 守卫 / 复核 / 点击），只是跳过
        "策略版必须也同意"这条仲裁——否则 hold 恒否决 hold，永远不出手。
        """
        if not self.config.allow_degraded_bid:
            return
        ticket = result.get("ticket") or {}
        if str(ticket.get("action") or "") != "hold":
            return
        if getattr(self, "_bid_attempts", 0) >= 5:
            return
        board = self._last_board
        cells = 0
        if board is not None:
            cells = sum(1 for row in board.cells for cell in row if cell in self._REVEALED_CELLS)
        bounds = None
        if cells > 0:
            try:
                bounds = valuation_mod.estimate(cells)
            except Exception as exc:  # 估值层坏掉不该阻断降级出价
                self._log_json("degraded_error", error=str(exc)[:200])
        low = int(getattr(bounds, "lo", 0) or 0) if bounds is not None else 0
        ref = panel.parse_reference_estimate(self._last_rows or ())
        if ref is not None:
            # 游戏给的整箱区间比"只看已翻 4~5 格"的外推可靠一个数量级：
            # 真机 16:46 模型 low=900 vs 参考估值下沿 11,250，出价 255 永远不成交。
            self._log_json("ref_estimate", low=ref[0], high=ref[1], model_low=low)
            if ref[0] > low:
                low = ref[0]
            # 真机 20:23：游戏自己给的区间是 142,700–858,900，实际箱值 284,100。
            # 旧口径只拿下沿再打 85 折（121,295），比游戏给的下沿还低，等于
            # 主动放弃所有"下沿之上但仍在区间内"的赢局。往中值走一点：
            # low ← 下沿 + blend×(上沿−下沿)，默认 0.20。
            try:
                blend = float(self.config.get("degraded_bid_ref_blend", 0.20))
            except (AttributeError, TypeError, ValueError):
                blend = 0.20
            blended = bidding.blend_reference_low(ref[0], ref[1], blend, floor=low)
            if blended > low:
                self._log_json("degraded_bid_ref_blend", ref_low=ref[0],
                               ref_high=ref[1], blended=blended, blend=blend)
                low = blended
        arena = const.canonical_arena(self.config.arena)
        highest = int(payload.get("current_highest") or 0)
        hard_cap = int(self.config.max_final_bid_cap or 0)
        if low <= 0:
            # 拿不到估值时的兜底：用场次表里的价值下沿（不是猜的）。
            # 只在对手最高价还不到下沿一半时出手——那是捡漏，不是赌。
            # 旧实现的 `getattr(arena, "value_lo", 0)` 取在**字符串**上，恒 0，
            # 所以这条兜底自上线起就没生效过（真机 7 条 degraded_bid 的 target 全 0）。
            floor = int(const.ARENA_VALUE_FLOOR.get(arena, 0) or 0)
            # 零观测时绝不吃满 low：只用「一口加价」且上限压到下沿的 1/3，
            # 避免把场次平均值当成这一局的下沿去顶价。
            step = int(const.ARENA_BID_STEPS.get(arena, 20_000) or 20_000)
            one_step_cap = min(floor // 3, highest + step) if floor > 0 else 0
            self._log_json("degraded_floor", floor=floor, highest=highest,
                           used=bool(floor > 0 and highest <= floor // 2),
                           one_step_cap=one_step_cap, cells=cells)
            if floor > 0 and highest <= floor // 2:
                low = floor
                hard_cap = min(hard_cap or one_step_cap, one_step_cap)
        plan = bidding.plan_bid(
            low=low,
            costs=int(self._spend_this_match),
            arena=arena,
            highest=int(payload.get("current_highest") or 0),
            balance=int(payload.get("balance") or self._last_balance or 0),
            hard_cap=hard_cap,
            ratio=float(self.config.degraded_bid_ratio),
        )
        self._log_json("degraded_bid", **plan.as_payload(),
                       phase=str(payload.get("phase") or ""), cells=cells,
                       highest=payload.get("current_highest"))
        if not plan.ok:
            return
        self._bid_attempts = getattr(self, "_bid_attempts", 0) + 1
        synthetic = {"execute": True, "ticket": {"action": "bid", "target_bid": plan.target}}
        self._execute_decision(payload, synthetic, arbitrate=False)

    def _degraded_clue(self, payload: dict[str, Any], phase: str) -> bool:
        """引擎整局空决策时的线索兜底：按「分数 ÷ 价格」挑一张便宜的，点它的竞价。

        真机 2026-12-29 20:12 那一局：三张卡 2,700 / 700 / 800 摆在眼前，
        引擎 `clue.decision={}`，插件一张都不买 → 整局零信息，终拍只能靠估值下沿
        瞎出价。买线索是**信息投资**，只要价格在上限内就该买，不该等引擎发话。
        """
        if not self.config.clue_auto_buy or self.config.dry_run:
            return False
        round_num = int(payload.get("round_num") or 0)
        if round_num and getattr(self, "_clue_round", -1) == round_num:
            return False
        cards = panel.clue_cards(self._last_rows or ())
        if not cards:
            return False
        price_per_score = int(getattr(self.config, "clue_price_per_score", 0) or 0)
        pick = clues.pick_clue(
            cards,
            int(self.config.clue_max_price),
            price_per_score=price_per_score,
            bought_kinds=self._bought_clue_kinds,
        )
        if pick is None:
            self._log_json(
                "degraded_clue_none", phase=phase, round_num=round_num,
                max_price=int(self.config.clue_max_price),
                cards=[{"price": c.get("price"), "score": c.get("score")} for c in cards][:5],
            )
            return False
        price = int(pick.get("price") or 0)
        # 价格读不到就**不点**：真机 20:22 点了「竞价@0」，不但没买到线索，
        # 还把面板推进到"已领取"态，剩下 3 个回合全被卡住。
        if price <= 0:
            self._log_json("degraded_clue_no_price", phase=phase, round_num=round_num,
                           cards=[{"price": c.get("price"), "text": str(c.get("text"))[:24]}
                                  for c in cards][:5])
            return False
        point = Point(int(pick["point"][0]), int(pick["point"][1]))
        ok = self._nav_click_point(point, f"线索竞价@{price:,}", source="clue:degraded")
        self._log_json(
            "degraded_clue", phase=phase, round_num=round_num, price=price,
            score=pick.get("score"), kind=pick.get("kind"),
            value_cap=pick.get("value_cap"), clicked=ok,
        )
        if ok:
            self._clue_round = round_num
            self._spend_this_match += price
            kind = pick.get("kind")
            if kind and kind not in self._bought_clue_kinds:
                self._bought_clue_kinds.append(str(kind))
        return ok

    def _handle_phase(self, phase: str, payload: dict[str, Any], result: dict[str, Any]) -> OperationRoundResult:
        if phase != "SETTLEMENT":
            # 只要见过一次"非结算"阶段，就允许下一次结算记账（见 _handle_settlement）
            self._exit_settlement_seen = True
        if phase == "FINAL_BID":
            ticket = result.get("ticket") or {}
            log.info(
                f"[auction_omni] 终拍 action={ticket.get('action')} target={ticket.get('target_bid')} "
                f"walk={ticket.get('walk_away_bid')} highest={payload.get('current_highest')} "
                f"| {ticket.get('reason') or result.get('blocked_reason') or ''}"
            )
            self._execute_decision(payload, result)
            # 引擎说 hold（置信度不足）时不再空手到终局：按估值下沿打折出价。
            # 依据：不出价 = 固定亏入场费+线索费；只有"赢家高于价值成交"时没拍上的人
            # 才分到钱（见 docs/12）。所以低置信的正确动作是"小口试探"，不是躺平。
            self._degraded_bid(payload, result)
            return self.round_wait(status=const.NODE_STATUS["FINAL_BID"], wait=0.5)
        if phase in ("CLUE_BUY", "CLUE_AUCTION"):
            self._log_json("clue", phase=phase, decision=result.get("decision") or {})
            if self._buy_clue(payload, phase):
                return self.round_wait(status="已买线索", wait=0.6)
            # 引擎给空决策（真机每回合都是 `{}`）时不能就这么滑过去：
            # 一局 4 个线索回合全空 = 整局零信息。
            if not (result.get("decision") or {}):
                if self._degraded_clue(payload, phase):
                    return self.round_wait(status="已按价值买线索", wait=0.6)
            return self.round_wait(status=const.NODE_STATUS.get(phase, phase), wait=0.6)
        if phase == "SETTLEMENT":
            res = self._handle_settlement(payload)
            # 结算页必须自己按「下一步」离开：真机 16:38 就卡在 BID LOST 页，
            # 每 7 秒记一次 settlement_dup_blocked，一年多轮全是原地打转。
            self._advance_settlement()
            return res
        if phase == "MATCH_READY":
            # 匹配成功弹窗（「拒绝 / 准备」）：不点准备永远进不了对局
            if self._plan_ready():
                return self.round_wait(status="已点准备，等待进入对局", wait=0.8)
            return self.round_wait(status=const.NODE_STATUS.get(phase, "准备阶段"), wait=0.8)
        if phase != "LOBBY":
            # 离开大厅就清掉"场次已点过"的记号：下一次回大厅要重新选场
            self._arena_clicked = False
        if phase == "LOBBY":
            self._plan_lobby(payload)
            return self.round_wait(status=const.NODE_STATUS["LOBBY"], wait=1.0)
        return self.round_wait(status=const.NODE_STATUS.get(phase, "等待画面"), wait=0.8)

    def _plan_ready(self) -> bool:
        """匹配成功弹窗：点「准备」。返回本轮是否点了。

        真机实拍（2026-12-29 13:09）：标题「匹配成功 / 全员准备后将进入 / 富豪场」，
        四个头像 + 底部「拒绝」「准备」。旧实现在 MATCH_READY 阶段只 round_wait，
        十秒后弹窗超时消失、退回大厅，又被判成"没匹配上"再点一次匹配 —— 于是永远
        在大厅与弹窗之间来回，一局也进不去。
        """
        texts = [lobby_mod.row_text(r) for r in (self._last_rows or [])]
        step = lobby_flow.plan(
            state=self._last_lobby,
            texts=texts,
            target_agent=self.config.agent,
            arena=self.config.arena,
            balance_known=True,
            arena_confirmed=True,
        )
        if step.kind is not lobby_flow.StepKind.READY:
            return False
        hit = self._ready_button_point()
        if hit is None:
            self._log_json("ready_no_text", want=list(step.texts), texts=texts[:12])
            return False
        self._log_json("ready_step", **step.as_payload())
        clicked = self._nav_click_point(Point(hit[0], hit[1]), step.label, source="lobby:ready")
        if clicked:
            # 真机 21:01：结算页还没走完就连点两次「准备」，3 秒内开出两个空局
            # （omni-…-d17fba / omni-…-75e922，0 回合 0 线索），局数被灌水。
            # 15 秒内不重复开新局：同一次进局只允许一个幂等键。
            now_ts = time.time()
            if now_ts - float(getattr(self, "_match_open_ts", 0.0)) < 15.0:
                self._log_json(
                    "match_open_suppressed",
                    since=round(now_ts - float(getattr(self, "_match_open_ts", 0.0)), 1),
                )
                return True
            self._match_open_ts = now_ts
            # 确认进入对局才开新局：幂等键在这一刻生成一次（旧的实现在结算里换键，
            # 结果每帧结算都变成"新的一局"，ledger/intents/guard 全被重置）。
            self._match_id = f"{self._session_id}-{uuid.uuid4().hex[:6]}"
            # 对局期间把游戏钉在最上层：一条龙自己的窗口会盖住画面，按屏幕坐标的
            # 点击会落到它身上（20:14 点进了它自己的「确认」弹窗）。
            pinned = input_helper.pin_game_on_top(self.ctx, True)
            self._log_json("pin_on_top", pinned=pinned, match_id=self._match_id)
            self._spend_this_match = 0
            self._bid_this_match = 0
            self._settle_sig = None
            self._last_bid = 0
            self._clue_round = -1
            self._bid_attempts = 0
            self._bought_clue_kinds = []
            self._settled_match_id = None
            self._exit_settlement_seen = True
            try:
                self.ctx_bridge.guard.start_match(self._match_id)
            except Exception as exc:  # 守卫重启失败不该挡住进局
                log.warning(f"[auction_omni] guard.start_match 失败：{exc}")
            self._log_json("match_open", match_id=self._match_id,
                           matches=self._matches_done + 1)
        return clicked

    def _ready_button_point(self) -> Optional[tuple[int, int]]:
        """在准备弹窗里找**按钮**，而不是标题里的「准备」。

        真机事故（2026-12-29 13:11）：标题是「全员准备后将进入」，里面也含「准备」，
        `plan_text_point` 按先命中先用，于是点到了 (959,409) —— 那是标题那一行，
        按钮其实在最底部（约 y=757）。所以这里先要"文本与按钮完全相等"的行，
        多个候选取 y 最大的那个（弹窗按钮在下）。
        """
        exact: list[tuple[int, int, int]] = []
        loose: list[tuple[int, int, int]] = []
        for row in self._last_rows or ():
            text = lobby_mod.row_text(row).strip()
            x = int(getattr(row, "x", 0) or 0)
            y = int(getattr(row, "y", 0) or 0)
            if text in lobby_flow.READY_TEXTS:
                exact.append((y, x, y))
            elif any(word in text for word in lobby_flow.READY_TEXTS):
                loose.append((y, x, y))
        pool = exact or loose
        if not pool:
            return None
        y, x, _ = max(pool)
        return x, y

    def _plan_lobby(self, payload: dict[str, Any]) -> None:
        """大厅决策：报告 + （可选）自动走「选角色 → 选场次 → 匹配」。"""
        state = self._last_lobby
        if state is None:
            return
        balance = state.balance if state.balance is not None else self._last_balance
        room, why = lobby_mod.select_room(
            state,
            available=balance,
            unit_value=self.config.room_unit_value,
            min_margin=self.config.min_room_margin,
        )
        self._log_json("lobby", arena=state.arena, rooms=state.as_payload()["rooms"],
                       balance=balance, picked=(room.index if room else None), reason=why)
        log.info(f"[auction_omni] 大厅：{why}")
        if self.config.auto_match:
            # 真机教训（2026-12-29）：这个大厅**没有房间卡片**，只有三张场次卡 +
            # 右下角「匹配」。原实现把 `_drive_lobby` 挡在 `select_room` 之后，
            # 于是 rooms 为空就直接 return，状态机永远停在大厅。
            # 自动匹配跟"房间是否解析出来"无关，必须先走流程。
            self._drive_lobby(state)
            return
        if room is None:
            return
        if not self.config.auto_enter_room:
            log.info("[auction_omni] 自动进房已关闭（auto_enter_room=False），仅报告建议")
            return
        point = self._scale_point(const.ROI_LOBBY_ENTER_BTN, tuple(payload.get("_image_shape") or ()))
        self._click(point, f"enter_room#{room.index}")

    # ─── 大厅流程：选角色 → 选场次 → 匹配（每轮一步，状态每轮重算）────────
    def _drive_lobby(self, state: lobby_mod.LobbyState) -> None:
        """真机教训：角色**必须在匹配前**选定（匹配后换不了人）。

        因此这里只在大厅阶段动作；一旦进入对局阶段，``_plan_lobby`` 根本不会被调用
        （见 ``run_loop`` 的 phase 分派），也就不会去碰选人界面。
        """
        texts = [lobby_mod.row_text(r) for r in (self._last_rows or [])]
        # 场次硬闸（真机 2026-12-29 15:42 实证）：大厅是三张场次卡横排，
        # 旧实现读不到卡仍盲点「匹配」→ 进的是游戏当时高亮的那张（当天是新贵场，
        # 50,000 门票 + 整局支出全部按大众场的估值在算）。这里改成：
        # 读到卡 → 只点配置的那张；读不到 → 一张都不点，把当帧文本留给事后定位。
        cards = tuple(getattr(self, "_arena_cards", ()) or ())
        if not cards:
            if not getattr(self, "_lobby_no_cards_logged", False):
                self._lobby_no_cards_logged = True
                self._log_json("lobby_no_cards", arena=self.config.arena, texts=texts[:16])
                log.warning("[auction_omni] 大厅：三张场次卡一张都没读到，不点匹配")
            return
        target_card = lobby_mod.pick_arena_card(cards, self.config.arena)
        if target_card is None:
            self._log_json("arena_missing", want=const.canonical_arena(self.config.arena),
                           have=[c.arena for c in cards])
            log.warning(f"[auction_omni] 大厅：没读到配置的场次卡（{self.config.arena}），不点匹配")
            return
        if not self._arena_clicked:
            point = Point(int(target_card.cx), int(target_card.name_y))
            if self._nav_click_point(point, f"选场次@{target_card.label}", source="lobby:card"):
                self._arena_clicked = True
                self._log_json("arena_pick", arena=target_card.arena, fee=target_card.fee,
                               bankroll=target_card.bankroll, point=[target_card.cx, target_card.name_y])
                # 点已有的场次画面不变，清掉帧差基线，避免门控连判"无变化"
                self._gate.reset()
                self._stale.reset()
            return
        step = lobby_flow.plan(
            state=state,
            texts=texts,
            target_agent=self.config.agent,
            arena=self.config.arena,
            balance_known=state.balance is not None or self._last_balance is not None,
            arena_confirmed=bool(self._arena_clicked),
        )
        self._log_json("lobby_step", **step.as_payload())

        if step.kind is lobby_flow.StepKind.WAIT:
            if not self._lobby_wait_logged:
                self._lobby_wait_logged = True
                log.info(f"[auction_omni] 大厅：{step.label}（{step.reason}）")
            return
        if step.kind is lobby_flow.StepKind.STOP:
            # 认不出画面就停手，把当帧文本留给事后定位（同 nav_stuck 的思路）
            if not self._lobby_stuck_logged:
                self._lobby_stuck_logged = True
                self._log_json("lobby_stuck", reason=step.reason, texts=texts[:16])
                log.warning(f"[auction_omni] 大厅：{step.reason}，已把当帧 OCR 文本写入 lobby_stuck")
            return
        self._lobby_wait_logged = False
        self._lobby_stuck_logged = False

        # ① 头像这类没有文字的元素：只用 ROI
        if step.kind is lobby_flow.StepKind.CLICK_AREA:
            if not step.area or not self._last_shape:
                log.warning(f"[auction_omni] 大厅：{step.label} 缺 ROI 或画面尺寸，不点")
                return
            point = self._scale_point(step.area, self._last_shape)
            self._nav_click_point(point, step.label, source="area:avatar")
            return

        # ② 文字类动作：先在当帧 OCR 里找框
        if step.kind is lobby_flow.StepKind.MATCH and not step.texts:
            # 「匹配」按钮 OCR 读不到字（真机 06:41 实证），只能按 ROI 点。
            # 它要花门票，所以走 `_click`（dry_run / 预算 / 幂等都在那条路上）。
            if not step.area or not self._last_shape:
                log.warning(f"[auction_omni] 大厅：{step.label} 缺 ROI 或画面尺寸，不点")
                return
            point = self._scale_point(step.area, self._last_shape)
            self._click(point, step.label)
            return
        hit = nav_flow.plan_text_point(self._last_rows, step.texts)
        if hit is None:
            self._log_json("lobby_no_text", want=list(step.texts), texts=texts[:16])
            log.info(f"[auction_omni] 大厅：没找到「{'/'.join(step.texts)}」，下一帧再试")
            return
        point = Point(hit[0], hit[1])
        if step.costs_money:
            # 匹配会花门票，走 dry_run 拦截的那条路
            self._click(point, step.label)
        else:
            ok = self._nav_click_point(point, step.label, source="lobby:ocr")
            if ok and "选场次" in (step.label or ""):
                # 记住"场次已点过"，下一轮才能走到 ⑤（否则同屏三张卡会每轮都点）
                self._arena_clicked = True
                # 点完立刻把帧差基线清掉：真机上「点已有的场次」画面不会变，
                # 不清基线的话门控会连着判 14 轮"画面无变化"，把后面的匹配拖死
                # （2026-12-29 06:51 真机实证）。
                self._gate.reset()
                self._stale.reset()

    # 结算页的推进按钮（真机 16:38 的 BID LOST 页左下就是「下一步」）
    def _advance_settlement(self) -> bool:
        """结算页必须自己按「下一步/返回大厅」，否则永远停在 BID LOST 页。

        真机 2026-12-29 16:38：卡在结算页，每 7 秒一条 settlement_dup_blocked，
        余额也被读成「获拍者花费 83,700」。推进按钮不是花钱动作，走导航点击。
        """
        rows = self._last_rows or ()
        hits = panel.buttons(rows, ("下一步", "返回大厅", "继续", "确定"))
        if not hits:
            self._log_json("settle_advance_missing",
                           texts=[panel.row_text(r) for r in rows][:20], rows=len(rows))
            # 真机 2026-12-29 19:51 的 BID LOST 页：按钮是「下一步」，但屏幕上还有一行
            # 「点击空白处继续」。OCR 有时读不到那个黑底白字的胶囊按钮（实测 texts 里
            # 只有 获拍者/盲盒价值/获拍者花费/获拍者收益/2P/3P），于是整页卡死。
            # 兜底：点对话框右侧的盘面空白区（不是任何按钮），这条路径同样只推进、不花钱。
            now = time.time()
            if now - float(getattr(self, "_settle_blank_ts", 0.0)) < 2.0:
                return False
            self._settle_blank_ts = now
            if not self._last_shape:
                return False
            blank = self._scale_point((1560, 560, 1700, 700), self._last_shape)
            ok = self._nav_click_point(blank, "结算推进：点空白处", source="settle:blank")
            self._log_json("settle_advance_blank", point=(blank.x, blank.y), clicked=ok)
            return ok
        now = time.time()
        if now - float(getattr(self, "_settle_advance_ts", 0.0)) < 2.5:
            return False
        self._settle_advance_ts = now
        btn = hits[0]
        ok = self._nav_click_point(_as_point(btn.point), f"结算推进：{btn.text}",
                                   source="settle:advance")
        self._log_json("settle_advance", text=btn.text, clicked=ok)
        return ok

    def _handle_settlement(self, payload: dict[str, Any]) -> OperationRoundResult:
        # 结算页上的数字是「一点一点跳出来」的（真机 20:23：盲盒价值
        # 1,350 → 2,500 → 284,100，最终收益 +52,300），动画没走完就读，
        # 读到的全是中间值。
        #
        # 但真机 21:01 那局的结算页只存在了 2 秒（21:01:44 动画中 → 21:01:46 已回到大厅），
        # 「等两帧指纹相同」等于永远读不到：逐局复盘一跑就露出 12/14 局没有结算数据。
        # 现在改成：**第一帧就可信就立刻记账**，不可信才退回「等指纹稳定」。
        rows_now = self._last_rows or ()
        sig = accounting.settlement_signature(rows_now)
        preview = accounting.parse_settlement_rows(rows_now)
        if not accounting.panel_is_credible(
            preview.get("box_value"), preview.get("winner_spend")
        ):
            if getattr(self, "_settle_sig", None) != sig:
                self._settle_sig = sig
                self._log_json("settlement_animating", signature=sig[:120])
            return self.round_wait(status="结算动画中", wait=0.4)
        self._log_json(
            "settlement_credible",
            box=preview.get("box_value"),
            spend=preview.get("winner_spend"),
            first_frame=getattr(self, "_settle_sig", None) != sig,
        )
        # 余额只认 HUD 上的读数：结算面板里的「231,800」是获拍者花费，
        # 早先被当成"我们的余额"读进来，于是 balance_mismatch 满屏。
        balance = self._last_balance if self._last_balance is not None else payload.get("balance")
        # 结算页的原始 OCR 每局记一次：19:51 那局的账是错的（net=117215=spend），
        # 而屏幕上写的是「盲盒价值 3,900 / 获拍者花费 223,600 / 获拍者收益 -219,200 /
        # BID LOST」。先留原文，再谈怎么算，别拿臆测的数喂账本。
        if getattr(self, "_settle_raw_logged", None) != self._match_id:
            self._settle_raw_logged = self._match_id
            self._log_json(
                "settlement_raw",
                match_id=self._match_id,
                texts=[panel.row_text(r) for r in (self._last_rows or ())][:20],
                payload={k: payload.get(k) for k in ("net", "final_bid", "won", "balance")},
            )
        # 面板上的三个数是这一局唯一的权威：盲盒价值 / 获拍者花费 / 获拍者收益。
        # 旧实现只把 payload 里的 net 当成 net，而预测器根本不回 net（真机每局都是
        # 空 dict），于是 `net` 落到「余额相减」这条脏路径上——19:51 记成 +117,215
        # （等于线索费），屏幕上却是 −219,200 的 BID LOST。
        parsed = preview
        # 动画中段的读数会给出「盲盒价值 243 / 获拍者花费 231,800」这种自相矛盾的
        # 组合（真机 20:21 就是这么写进账本的，逐局复盘一跑就露馅）。金额差一个数量级
        # 以上时不当真值，继续等动画，别拿中间帧冒充结算。
        box_v = parsed.get("box_value")
        spend_v = parsed.get("winner_spend")
        if (
            isinstance(box_v, int)
            and isinstance(spend_v, int)
            and spend_v >= 10000
            and box_v * 10 < spend_v
        ):
            self._log_json("settlement_implausible", box=box_v, spend=spend_v, sig=sig[:80])
            return self.round_wait(status="结算读数可疑，等动画", wait=0.4)
        screen: dict[str, Any] = {
            key: payload.get(key) for key in ("net", "final_bid", "won")
            if payload.get(key) is not None
        }
        if parsed.get("won") is None and parsed.get("winner_spend") is not None:
            # 面板没有 BID WIN/LOST 字样时，用「获拍者花费 == 我最后一次出价」判胜负：
            # 真机 20:23 那局 OCR 只读到「获拍者/获拍者花费/盲盒价值」三行，
            # won 为空 → 旧逻辑既不记赢也不记输，账本永远缺一个字段。
            last_bid = int(getattr(self, "_last_bid", 0) or 0)
            if last_bid > 0:
                guessed = int(parsed["winner_spend"]) == last_bid
                parsed["won"] = guessed
                self._log_json("settlement_won_inferred", last_bid=last_bid,
                               winner_spend=parsed["winner_spend"], won=guessed)
                if guessed and parsed.get("winner_net") is not None:
                    screen["net"] = parsed["winner_net"]
        if parsed.get("box_value") is not None:
            screen["box_value"] = parsed["box_value"]
        if parsed.get("won") is not None and "won" not in screen:
            screen["won"] = parsed["won"]
        # 只有「我方就是获拍者」时，面板上的花费/收益才是我们的数字；
        # BID LOST 时那是**对手**的收益（-219,200），记成自己的账就是凭空亏一笔。
        if parsed.get("won") is True:
            if parsed.get("winner_spend") is not None:
                screen["final_bid"] = parsed["winner_spend"]
            if parsed.get("winner_net") is not None:
                screen["net"] = parsed["winner_net"]
        self._log_json("settlement_parsed", won=parsed.get("won"),
                       box_value=parsed.get("box_value"),
                       winner_spend=parsed.get("winner_spend"),
                       winner_net=parsed.get("winner_net"),
                       cost_ledger=int(getattr(self, "_bid_this_match", 0)))
        info = accounting.resolve_settlement(match_id=self._match_id, screen=screen)
        # 幂等（真机 2026-12-29 15:13 实证：结算页停留期间每 ~8s 记一局，
        # matches 1→10、net 全 0，且每次把 _spend/_clue_round/_bid_attempts 清零）。
        # 两道条件缺一不可：
        #   ① 本局已经记过 → 不再记（挡住同一画面抖动）；
        #   ② 必须见过一次「非 SETTLEMENT」阶段 → 才允许下一次结算
        #      （挡住"换了 match_id 又来一次"）。
        if getattr(self, "_settled_match_id", None) == self._match_id:
            self._log_json("settlement_dup_blocked", match_id=self._match_id,
                           matches=self._matches_done)
            return self.round_wait(status="本局已结算，等离开结算页", wait=1.0)
        if getattr(self, "_exit_settlement_seen", True) is False:
            self._log_json("settlement_requires_exit", match_id=self._match_id)
            return self.round_wait(status="结算页未离开，不重复记账", wait=1.0)
        belongs, why = accounting.belongs_to_current_match(info, self._match_id)
        # `None` = 判不了（信息不足），与 `False` 一样**不许记**：
        # 原来写 `is False`，把"判不了"当成"是本局"，等于闸门在它该拦的时候闭嘴。
        if belongs is not True:
            # 结算帧可能延迟于换局：宁可少记一局，也不能把上局的收益记到本局头上
            self._log_json("settlement_rejected", reason=why, **info.as_payload())
            log.warning(f"[auction_omni] 结算帧无法确认为本局（{why}），不记账也不推进局数")
            return self.round_wait(status="结算帧待复核", wait=1.2)

        balance_check = accounting.reconcile_lobby_balance(
            self._last_balance, balance, self._spend_this_match
        )
        net: Optional[int] = info.fields.get("net")
        if net is None and parsed.get("won") is not False:
            # 只在"没输"或"不知道输赢"时退回余额相减：BID LOST 时余额变化里
            # 混着对手成交与退款，相减出来的数没有含义（19:51 就是这么错的）。
            net = balance_check.get("delta")
        if net is None and parsed.get("won") is False:
            # 输了：这一局真正花掉的就是线索费（出价没成交，钱还在自己账上）。
            net = -int(self._spend_this_match)
            self._log_json("settlement_net_from_clue", net=net,
                           clue_spend=int(self._spend_this_match))
        if net is None:
            self._log_json("settlement_net_unknown", won=parsed.get("won"),
                           balance_delta=balance_check.get("delta"),
                           spend=int(self._spend_this_match))
        if balance_check.get("verdict") not in (None, "ok", "unknown"):
            self._log_json("balance_mismatch", **balance_check)
            log.warning(
                f"[auction_omni] 余额对账不平：{balance_check.get('verdict')} "
                f"delta={balance_check.get('delta')} 预期={balance_check.get('expected')}"
            )
        if info.conflicts:
            self._log_json("settlement_conflict", conflicts=list(info.conflicts))
        self._matches_done += 1
        # 连续亏损计数供 M6「连续亏损 ≥ 3 局 → 降低风险预算」使用。
        # 净收益为 None（读不到）时不加不减：把"未知"当成"亏损"会让规则提前收手。
        if net is not None:
            self._consecutive_losses = self._consecutive_losses + 1 if net < 0 else 0
        record = MatchRecord(
            match_id=self._match_id,
            venue=self.omni_cfg.venue,
            strategy=self.omni_cfg.strategy,
            risk=self.omni_cfg.risk,
            agent=self.omni_cfg.agent,
            clue_spend=int(self._spend_this_match),
            final_bid=int(getattr(self, "_bid_this_match", 0)),
            # 读不到净收益就记"只亏了实际付掉的线索费"，并在事件里标了 unknown；
            # 不把未成交的出价当成亏损（出价是承诺，没成交就还在自己账上）。
            net=(net if net is not None else -int(self._spend_this_match)),
        )
        try:
            self.ctx_bridge.ledger.add(record)
        except Exception as exc:
            log.warning(f"[auction_omni] 记账失败（不影响继续挂机）：{exc}")
        # 回头对账：这局的预测值 vs 实际到手（净收益 + 本局花费＝藏品实际价值）
        actual_value = (net or 0) + int(self._spend_this_match) + int(getattr(self, "_bid_this_match", 0))
        filled = self.truth.settle(self._match_id, {"final_value": float(actual_value)})
        self._log_json("settlement", match_id=self._match_id, net=net, truth_settled=filled,
                       spend=int(self._spend_this_match),
                       bid_spend=int(getattr(self, "_bid_this_match", 0)),
                       won=parsed.get("won"), matches=self._matches_done,
                       style=self.config.final_style)
        log.info(
            f"[auction_omni] 第 {self._matches_done} 局结算：净收益 {net}"
            f"（{'赢' if parsed.get('won') else ('输' if parsed.get('won') is False else '未知')}）"
            f"，线索 {self._spend_this_match}，出价 {getattr(self, '_bid_this_match', 0)}"
        )
        self._spend_this_match = 0
        self._bid_this_match = 0
        # 结算页要离开时把置顶撤掉：否则一条龙 GUI 永远在游戏后面，
        # 用户想手动改配置/看日志都点不到窗口。
        if input_helper.pin_game_on_top(self.ctx, False):
            self._log_json("unpin_top", match_id=self._match_id)
        # 每局复位"已买线索回合"与"已出价次数"：它们都是**单局**状态，
        # 跨局残留会让下一局一张线索都不买、一次价都不出。
        self._clue_round = -1
        self._bid_attempts = 0
        self._bought_clue_kinds = []
        # match_id **不在这里换**：在结算处理器里换键，等于把幂等键与"这一局"解绑，
        # Ledger/intents/guard 全被搬到新键上，旧的记账对象直接消失（真机 14 条假结算）。
        # 新键只在真正"开一局"时生成——见 `_plan_ready` 成功之后。
        self._settled_match_id = self._match_id
        self._exit_settlement_seen = False
        target = self.config.target_matches
        if target > 0 and self._matches_done >= target:
            self._shutdown_bridge()
            return self.round_success(status="达到目标局数")
        return self.round_wait(status=const.NODE_STATUS["SETTLEMENT"], wait=1.5)

    def _shutdown_bridge(self) -> None:
        if self._server is not None:
            self._server.stop()
            self._server = None
        self._write_dashboard()
        self._log_json("finish", matches=self._matches_done, balance=self._last_balance,
                       intents=self.intents.summary(limit=5))

    def _write_dashboard(self) -> None:
        """收尾时落一份看板。失败只记日志——看板坏了不该让整轮挂机判失败。"""
        if not self.config.dashboard_enabled:
            return
        try:
            ledger = self.ctx_bridge.ledger
            dash = viewer.build_dashboard(
                ledger.summary(),
                ledger.records,
                started_at=self._dash_started_at,
                ended_at=time.time(),
            )
            out_dir = self.data_dir / "dashboard"
            viewer.write_dashboard(out_dir / "latest.html", dash, fmt="html")
            viewer.write_dashboard(out_dir / "latest.json", dash, fmt="json")
            log.info("[auction_omni]\n" + viewer.render_text(dash))
        except Exception as exc:  # pragma: no cover - 看板不是关键路径
            self._log_json("dashboard_error", error=str(exc))
            log.warning(f"[auction_omni] 看板生成失败：{exc}")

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

        # 时延计时：capture/ocr/board 在 _capture 里打点，decide/bridge/act 在下面补。
        # 只在真正走到决策的那一轮落 perf 事件，被帧差门控跳过的轮次不产日志。
        timer = timing.StageTimer()
        image, payload = self._capture(timer=timer)
        if image is None:
            self.ctx_bridge.watchdog.note_unknown()
            return self.round_wait(status="等待游戏画面", wait=1.2)

        # 帧差门控：静态画面不重复跑决策。三种后续动作由 StaleWatch 决定——
        # 跳过 / 前置游戏窗口（最小化时截图是缓存帧，画面永远"没变"）/ 强制重算。
        if self.config.frame_gate_enabled and not self._gate.has_changed(image):
            action = self._stale.note(same_frame=True)
            self._idle_ticks += 1
            if action == vision_gate.StaleWatch.REFOCUS:
                self._refocus_game_window()
                return self.round_wait(status="画面停滞，已尝试前置游戏窗口", wait=0.8)
            if action == vision_gate.StaleWatch.SKIP:
                return self.round_wait(status="画面无变化", wait=0.4)
        else:
            self._stale.note(same_frame=False)
            self._idle_ticks = 0

        phase = str(payload.get("phase") or "UNKNOWN")
        forced, force_why = board_mod.override_phase(phase, payload.get("_texts") or ())
        if forced != phase:
            # 只升不降：真机 19:50 屏幕已经是「最终出价 01:00」，引擎到 19:51:14
            # 才认出来；这段时间里插件以为还在线索回合，一次价都不出。
            self._log_json("phase_override", tree=phase, screen=forced, why=force_why)
            phase = forced
            payload["phase"] = forced
        if phase != self._last_phase:
            self._phase_since = time.time()

        # 从任意界面导航到拍卖大亨。必须放在 watchdog 之前：否则每一轮都记一次
        # unknown，20 轮后照样报「长时间无法识别画面」，导航永远轮不到动手——
        # 这正是真机上"卡住不动"的直接原因。
        if phase in nav_flow.IN_MATCH_PHASES:
            self._last_match_phase_at = time.time()
        if phase not in nav_flow.AUCTION_PHASES and not self._nav_suppressed():
            # 导航失败最多是"这一轮没走成"，绝不该把整条指令打成「执行失败」。
            # 真机首启就因为 _log_json 的参数名撞车，异常冒到 operation.execute
            # 直接终止了挂机；那次是 TypeError，但任何异常都同一后果。
            try:
                nav_result = self._run_nav(phase, payload.get("_texts") or [])
            except Exception as exc:
                # 这里故意宽捕：导航是本插件里唯一"外部世界不可控"的一段，
                # 任何异常降级成"这一轮等待"都比整条指令失败划算，且下面会写日志。
                log.warning(f"[auction_omni] 导航异常，降级为等待：{exc!r}")
                self._log_json("nav_error", phase=phase, error=repr(exc)[:300])
                return self.round_wait(status="导航异常，稍后重试", wait=1.0)
            if nav_result is not None:
                return nav_result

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
                           balance_missing=balance is None,
                           blocks_buy=self.config.balance_backoff_blocks_buy)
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

        # 恢复导航：判"卡住了"并给出一个语义动作。动作带幂等键，
        # 同一帧重复算出来不会连点（否则会对着弹窗猛戳）。
        plan = recovery_mod.plan_recovery(
            phase,
            payload.get("_texts") or [],
            unknown_streak=self.ctx_bridge.watchdog.unknown,
            stuck_seconds=time.time() - self._phase_since,
            stuck_limit=float(self.config.stuck_seconds_limit),
        )
        if plan.action is recovery_mod.Recovery.STOP:
            self.ctx_bridge.watchdog.halt(plan.reason)
            self._log_json("recovery_stop", **plan.as_payload())
            return self.round_wait(status=f"停手：{plan.reason}", wait=1.0)
        if plan.is_action:
            self._handle_recovery(plan, payload)
            return self.round_wait(status=f"恢复：{plan.action.value}", wait=1.0)

        self.ctx_bridge.watchdog.note_success()
        if phase != self._last_phase:
            self._last_phase = phase
            self._log_json("phase", phase=phase, round_num=payload.get("round_num"), balance=balance)

        timer.mark("decide")
        result = self.ctx_bridge.bridge.handle(payload) or {}
        timer.mark("bridge")
        round_result = self._handle_phase(phase, payload, result)
        timer.mark("act")
        self._log_perf(timer, phase)
        return round_result

    # ------------------------------------------------------------------ 时延
    def _log_perf(self, timer: timing.StageTimer, phase: str) -> None:
        """落一条 ``perf`` 事件；超预算只告警不改变行为。

        为什么不让它参与决策：慢一帧不等于该弃牌，但如果它悄悄成为常态，
        docs/07 的「端到端 p99 < 1s」就永远过不了，而且没人会发现。
        """
        try:
            verdict, note = timing.budget_verdict(
                timer.total_ms(), float(self.config.latency_budget_ms)
            )
            report = timer.report()
            self._log_json("perf", phase=phase, verdict=verdict, note=note, **report)
            if verdict == "over":
                log.warning(
                    f"[auction_omni] 单轮 {report['total_ms']}ms 超预算 "
                    f"{int(self.config.latency_budget_ms)}ms | {note}"
                )
        except Exception as exc:  # pragma: no cover - 测量失败不许影响主流程
            log.debug(f"[auction_omni] perf 记录失败：{exc}")


__all__ = ["AuctionOmniApp"]
