"""v1.1.0 决策桥服务端（进程内线程）+ 看板 API。

为什么把它放在插件里而不是单独起进程：
  * afk 的执行底盘原本要连一个闭源预测器；把桥放进同一进程后，
    「同一份帧、同一份引擎、同一份账本」三者不再跨进程失配；
  * 进程内 HTTP 只是对外兼容层（afk 客户端、悬浮窗、外部看板都能连），
    端口默认 8123，与 ``predictor_bridge.DEFAULT_BASE_URL`` 对齐。

契约要求（``contracts/bridge_contract.json`` v1.1.0）：
  * ``/health`` 必须给 ``algo_epoch=110`` 且**永不**返回 403；
  * 决策信封的终拍上限是三态的：``>0`` 可出价、``==0`` 明确停手、``None`` 上限不可用；
  * ``busy`` / ``provisional`` / ``refreshing`` / 未 ``committed`` 的决定一律不得成交。
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import asdict, is_dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

from . import const
from .engine.config import OmniConfig
from .engine.execution import ExecutionGuard
from .engine.journal import Journal
from .engine.ledger import Ledger
from .engine.market import MarketMonitor
from .engine.one_dragon import OneDragonBridge
from .intents import IntentLedger
from .watchdog import StreakGuard

try:  # 一条龙运行时装的是标准 logging
    from one_dragon.utils.log_utils import log
except Exception:  # pragma: no cover - 单测环境没有一条龙
    import logging

    log = logging.getLogger("auction_omni")


def _as_dict(obj: Any) -> dict[str, Any]:
    if obj is None:
        return {}
    if isinstance(obj, dict):
        return dict(obj)
    if is_dataclass(obj):
        return asdict(obj)
    for attr in ("to_dict", "_asdict"):
        method = getattr(obj, attr, None)
        if callable(method):
            try:
                value = method()
                if isinstance(value, dict):
                    return value
            except Exception:  # pragma: no cover
                continue
    return {}


class BridgeContext:
    """一条龙与桥共享的全部状态。"""

    def __init__(self, cfg: OmniConfig, *, journal_path: Optional[str] = None,
                 ledger_path: Optional[str] = None) -> None:
        self.cfg = cfg
        self.bridge = OneDragonBridge(cfg)
        self.risk = None
        self.guard = ExecutionGuard(cfg)
        self.watchdog = StreakGuard(max_consecutive=cfg.max_consecutive_failures)
        self.market = MarketMonitor()
        self.ledger = Ledger()
        self.journal = Journal(Path(journal_path), persist=True) if journal_path else Journal()
        self.intents = IntentLedger(ledger_path) if ledger_path else None
        self.started_at = time.time()
        self.matches_played = 0
        self.last_decision: dict[str, Any] = {}
        self.last_error: str = ""

    # ------------------------------------------------------------------ info
    def health(self) -> dict[str, Any]:
        return {
            "ok": True,
            "requires_activation": False,
            # auction_afk 的 check_predictor_compatibility() 直接读这四项：
            # bridge_compatible / version / min_plugin_version / contract_version / algo_epoch
            "bridge_compatible": True,
            "version": const.CONTRACT_VERSION,
            "min_plugin_version": const.MIN_PLUGIN_VERSION,
            "contract_version": const.CONTRACT_VERSION,
            "algo_epoch": const.ALGO_EPOCH,
            "plugin": const.APP_ID,
            "plugin_version": const.VERSION,
            "uptime_sec": round(time.time() - self.started_at, 1),
            "venue": self.cfg.venue,
            "risk_profile": self.cfg.risk,
            "matches_played": self.matches_played,
            "ledger_pending": len(self.intents.pending()) if self.intents else 0,
            "last_error": self.last_error,
        }

    def dashboard(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "market": self.market.snapshot() if hasattr(self.market, "snapshot") else {},
            "runs": self.journal.summary() if hasattr(self.journal, "summary") else {},
            "intents": self.intents.summary() if self.intents else {},
            "guard": self.guard.summary(),
            "watchdog": self.watchdog.summary(),
            "last_decision": self.last_decision,
            "health": self.health(),
        }
        return data


def build_envelope(ctx: BridgeContext, payload: dict[str, Any]) -> dict[str, Any]:
    """把引擎输出翻译成 v1.1.0 决策信封。纯函数，便于单测。"""
    engine_result: dict[str, Any] = {}
    error = ""
    try:
        engine_result = ctx.bridge.handle(payload) or {}
    except Exception as exc:  # 引擎异常 = 不可执行，绝不猜
        error = f"engine_error: {exc}"
        ctx.last_error = error
        log.exception("[auction_omni] 决策引擎异常")

    phase = str(payload.get("phase") or engine_result.get("phase") or "UNKNOWN")
    decision = _as_dict(engine_result.get("decision"))
    ticket = _as_dict(engine_result.get("ticket"))
    contract_ok = bool(engine_result.get("contract_ok"))
    blocked = engine_result.get("blocked")
    blocked_reason = str(engine_result.get("blocked_reason") or engine_result.get("contract_reason") or "")
    execute = bool(engine_result.get("execute")) and contract_ok and not error

    final_bid = _as_dict(decision.get("final_bid")) or ticket
    envelope: dict[str, Any] = {
        "ok": not error,
        "contract_version": const.CONTRACT_VERSION,
        "algo_epoch": const.ALGO_EPOCH,
        "phase": phase,
        "round_num": payload.get("round_num", 0),
        "arena": const.canonical_arena(payload.get("arena") or ctx.cfg.venue),
        "decision_id": uuid.uuid4().hex[:12],
        "ready": bool(engine_result.get("supported")) and not error,
        "busy": False,
        "refreshing": False,
        "provisional": bool(blocked),
        "committed": contract_ok,
        "trade_allowed": execute,
        "trade_block_reason": "" if execute else (blocked_reason or error or "no_executable_decision"),
        "lock_guard_status": "ok" if not ctx.watchdog.halted else "halted",
        "posterior_kind": _as_dict(engine_result.get("posterior")).get("kind"),
        "prediction": _as_dict(engine_result.get("posterior")),
        "outlook": _as_dict(decision.get("outlook")),
        "clue_buy": _as_dict(decision.get("clue_buy")),
        "clue_auction": _as_dict(decision.get("clue_auction")),
        "early_auction": _as_dict(decision.get("early_auction")),
        "final_bid": final_bid,
        "decision_timeout_alert": {"active": False, "threshold_ratio": 0.5},
        "exec": {
            "click": _as_dict(engine_result.get("click")),
            "contract_reason": engine_result.get("contract_reason", ""),
            "error": error,
        },
    }
    if error:
        envelope["trade_block_reason"] = error
    ctx.last_decision = envelope
    return envelope


def make_handler(ctx: BridgeContext, *, dashboard_port: Optional[int] = None):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"{const.APP_ID}/{const.VERSION}"

        def log_message(self, fmt: str, *args: Any) -> None:  # 静音默认 stderr 日志
            return

        # ------------------------------------------------------------ utils
        def _send(self, code: int, obj: Any) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _read_json(self) -> dict[str, Any]:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                length = 0
            if length <= 0:
                return {}
            raw = self.rfile.read(min(length, 4 * 1024 * 1024))
            try:
                data = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return {}
            return data if isinstance(data, dict) else {}

        # ------------------------------------------------------------- verbs
        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0].rstrip("/") or "/"
            if path in ("/health", "/api/health", "/api/bridge/health"):
                self._send(200, ctx.health())
            elif path in ("/api/dashboard", "/api/market", "/api/ledger"):
                self._send(200, ctx.dashboard())
            elif path == "/":
                self._send(200, {"plugin": const.APP_ID, "version": const.VERSION, "routes": [
                    "GET /health", "GET /api/bridge/health", "POST /api/bridge/onedragon",
                    "GET /api/dashboard"]})
            else:
                self._send(404, {"ok": False, "error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0].rstrip("/")
            if path != "/api/bridge/onedragon":
                self._send(404, {"ok": False, "error": "not_found"})
                return
            payload = self._read_json()
            if not payload:
                self._send(400, {"ok": False, "error": "empty_payload"})
                return
            envelope = build_envelope(ctx, payload)
            self._send(200, envelope)

    return Handler


class DecisionServer:
    """把一个 ThreadingHTTPServer 跑在守护线程里；失败不影响主流程。"""

    def __init__(self, ctx: BridgeContext, host: str = "127.0.0.1", port: int = const.BRIDGE_DEFAULT_PORT) -> None:
        self.ctx = ctx
        self.host = host
        self.port = int(port)
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def running(self) -> bool:
        return self._httpd is not None

    def start(self) -> bool:
        if self._httpd is not None:
            return True
        try:
            self._httpd = ThreadingHTTPServer((self.host, self.port), make_handler(self.ctx))
        except OSError as exc:
            self.ctx.last_error = f"bridge_bind_failed: {exc}"
            log.warning(f"[auction_omni] 决策桥端口 {self.port} 绑定失败（不影响挂机主流程）：{exc}")
            self._httpd = None
            return False
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="auction_omni_bridge", daemon=True)
        self._thread.start()
        log.info(f"[auction_omni] 决策桥已启动 http://{self.host}:{self.port}（契约 {const.CONTRACT_VERSION}）")
        return True

    def stop(self) -> None:
        httpd = self._httpd
        self._httpd = None
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:  # pragma: no cover
                pass
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.5)
