"""离线校验：不启动一条龙、不接游戏，验证整合层的契约与幂等。

跑法（仓库根目录）：
    D:/python.exe scripts/validate.py

检查项：
  1. 全部模块可编译
  2. IntentLedger 同签名只放行一次
  3. 崩溃恢复把 pending 降级为 orphan
  4. 两阶段余额对账四种判定
  5. 巡检把掉线判成 STOP、房间异常判成 BACK_TO_LOBBY
  6. 决策信封具备 v1.1.0 必备字段
  7. 引擎异常时信封必须 trade_allowed=False（不确定就不许成）
  8. 决策桥 HTTP /health 与 /api/bridge/onedragon 可用
"""
from __future__ import annotations

import json
import py_compile
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT.parent))  # 扫描根：包 auction_omni 在父目录

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, fn) -> None:
    try:
        detail = fn() or ""
        RESULTS.append((name, True, str(detail)))
    except Exception as exc:  # noqa: BLE001 - 校验器本身要把失败原因打出来
        RESULTS.append((name, False, f"{type(exc).__name__}: {exc}"))


def _compile_all() -> str:
    files = sorted(
        p
        for p in ROOT.rglob("*.py")
        if not {"scripts", "tests", "__pycache__", ".git"} & set(p.parts)
    )
    for path in files:
        py_compile.compile(str(path), doraise=True)
    return f"{len(files)} 个文件"


def _intent_idempotent() -> str:
    from auction_omni.intents import IntentLedger

    with tempfile.TemporaryDirectory() as tmp:
        ledger = IntentLedger(Path(tmp) / "i.jsonl")
        ok1, rec1 = ledger.begin("bid", "m1", 3, "FINAL_BID", 400_000, 350_000)
        ok2, rec2 = ledger.begin("bid", "m1", 3, "FINAL_BID", 400_000, 350_000)
        assert ok1 is True, "首次登记应放行"
        assert ok2 is False, "同签名第二次必须被拒"
        assert rec1.intent_id == rec2.intent_id
        ok3, _ = ledger.begin("bid", "m1", 3, "FINAL_BID", 650_000, 600_000)
        assert ok3 is True, "不同价格是新的合法出价"
    return "同价拒一次、异价放行"


def _intent_recovery() -> str:
    from auction_omni.intents import IntentLedger

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "i.jsonl"
        ledger = IntentLedger(path)
        ledger.begin("bid", "m1", 1, "FINAL_BID", 100_000, 50_000)
        reopened = IntentLedger(path)
        orphans = reopened.recover()
        assert len(orphans) == 1 and orphans[0].state == "orphan"
        report = reopened.settle_orphans(100_000)
        assert report["resolved"] == 1 and report["remaining"] == 0
        assert reopened.get(orphans[0].intent_id).state == "confirmed"
    return "pending → orphan → 对账 confirmed"


def _reconcile() -> str:
    from auction_omni.intents import reconcile_balance

    assert reconcile_balance(1000, 600, 400)["verdict"] == "matched"
    assert reconcile_balance(1000, 500, 400)["verdict"] == "unexpected_spend"
    assert reconcile_balance(1000, 900, 400)["verdict"] == "under_spend"
    assert reconcile_balance(1000, 1200, 0)["verdict"] == "income"
    return "matched/unexpected/under/income"


def _watchdog() -> str:
    from auction_omni.watchdog import Recovery, classify

    assert classify("FINAL_BID", ["连接已中断"]).recovery is Recovery.STOP
    assert classify("LOBBY", ["房间已解散"]).recovery is Recovery.BACK_TO_LOBBY
    assert classify("UNKNOWN", [], unknown_streak=3).recovery is Recovery.WAIT
    assert classify("UNKNOWN", [], unknown_streak=20).recovery is Recovery.BACK_TO_LOBBY
    assert classify("FINAL_BID", ["出价 400000"]).recovery is Recovery.CONTINUE
    return "掉线/房间异常/未知/黑屏 四类"


def _ctx_and_envelope():
    from auction_omni.bridge import BridgeContext, build_envelope
    from auction_omni.engine.config import OmniConfig

    cfg = OmniConfig().validate()
    with tempfile.TemporaryDirectory() as tmp:
        ctx = BridgeContext(cfg, journal_path=str(Path(tmp) / "journal"), ledger_path=str(Path(tmp) / "i.jsonl"))
        payload = {"phase": "FINAL_BID", "round_num": 4, "arena": "upstart",
                   "current_highest": 350_000, "balance": 1_200_000}
        return ctx, build_envelope(ctx, payload)


def _envelope_fields() -> str:
    required = {"ok", "contract_version", "algo_epoch", "ready", "busy", "provisional", "committed",
                "trade_allowed", "trade_block_reason", "decision_id", "final_bid", "prediction",
                "clue_buy", "clue_auction", "outlook", "lock_guard_status"}
    _ctx, envelope = _ctx_and_envelope()
    missing = required - set(envelope)
    assert not missing, f"缺字段：{sorted(missing)}"
    assert envelope["contract_version"] == "1.1.0"
    assert envelope["algo_epoch"] == 110
    return f"16 项必备字段齐全，phase={envelope['phase']}"


def _degrade_on_engine_error() -> str:
    from auction_omni.bridge import BridgeContext, build_envelope
    from auction_omni.engine.config import OmniConfig

    with tempfile.TemporaryDirectory() as tmp:
        ctx = BridgeContext(OmniConfig().validate(), journal_path=str(Path(tmp) / "j"),
                            ledger_path=str(Path(tmp) / "i.jsonl"))

        def boom(_payload):
            raise RuntimeError("synthetic engine failure")

        ctx.bridge.handle = boom  # type: ignore[assignment]
        envelope = build_envelope(ctx, {"phase": "FINAL_BID"})
        assert envelope["ok"] is False
        assert envelope["trade_allowed"] is False
        assert "engine_error" in envelope["trade_block_reason"]
    return "引擎抛错 → ok=False 且禁止成交"


def _http_bridge() -> str:
    from auction_omni.bridge import BridgeContext, DecisionServer
    from auction_omni.engine.config import OmniConfig

    with tempfile.TemporaryDirectory() as tmp:
        ctx = BridgeContext(OmniConfig().validate(), journal_path=str(Path(tmp) / "j"),
                            ledger_path=str(Path(tmp) / "i.jsonl"))
        server = DecisionServer(ctx, port=0)
        ok = server.start()
        assert ok, "桥未能绑定端口"
        try:
            port = server._httpd.server_address[1]  # noqa: SLF001 - 校验脚本要看真实端口
            base = f"http://127.0.0.1:{port}"
            health = json.load(urllib.request.urlopen(base + "/health", timeout=5))
            assert health["algo_epoch"] == 110 and health["requires_activation"] is False
            req = urllib.request.Request(
                base + "/api/bridge/onedragon",
                data=json.dumps({"phase": "FINAL_BID", "round_num": 2}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            envelope = json.load(urllib.request.urlopen(req, timeout=10))
            assert "trade_allowed" in envelope and envelope["contract_version"] == "1.1.0"
        finally:
            server.stop()
    return "GET /health + POST /api/bridge/onedragon"


def main() -> int:
    check("1 全模块可编译", _compile_all)
    check("2 意图幂等", _intent_idempotent)
    check("3 崩溃恢复", _intent_recovery)
    check("4 余额对账", _reconcile)
    check("5 异常巡检", _watchdog)
    check("6 信封字段", _envelope_fields)
    check("7 引擎异常降级", _degrade_on_engine_error)
    check("8 决策桥 HTTP", _http_bridge)

    failed = 0
    for name, ok, detail in RESULTS:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")
        if not ok:
            failed += 1
    print(f"\n{len(RESULTS) - failed}/{len(RESULTS)} 通过")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
