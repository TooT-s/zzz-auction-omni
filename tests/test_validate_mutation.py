"""变异自检：把实现对弄坏，确认 `scripts/validate.py` 的检查**真的会红**。

AGENTS.md §6.4：「没在植入错误上失败过的测试不算数」。本文件对每条契约检查
各植入一个变异，要求它必须抛 AssertionError；同时保留一条"原版全绿"的阴性对照，
否则"永远红"的检查器也能骗过这一层。
"""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def _load_validate():
    spec = importlib.util.spec_from_file_location("validate_under_test", ROOT / "scripts" / "validate.py")
    if spec is None or spec.loader is None:  # pragma: no cover
        raise RuntimeError("无法加载 scripts/validate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestValidateMutations(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.validate = _load_validate()

    # ---------------------------------------------------------------- 阴性对照
    def test_originals_all_pass(self) -> None:
        """原版实现下四项检查都必须通过——否则下面的"变异被抓"毫无意义。"""
        self.assertTrue(self.validate._envelope_fields())
        self.assertTrue(self.validate._degrade_on_engine_error())
        self.assertTrue(self.validate._intent_idempotent())
        self.assertTrue(self.validate._reconcile())

    # ---------------------------------------------------------------- 变异
    def test_missing_envelope_field_is_caught(self) -> None:
        from auction_omni import bridge

        real = bridge.build_envelope

        def broken(ctx, payload):
            env = dict(real(ctx, payload))
            env.pop("algo_epoch", None)
            return env

        with mock.patch.object(bridge, "build_envelope", broken):
            with self.assertRaises(AssertionError):
                self.validate._envelope_fields()

    def test_engine_error_not_degraded_is_caught(self) -> None:
        from auction_omni import bridge

        def never_degrades(ctx, payload):  # 引擎炸了也照样说"能成交"
            return {"ok": True, "trade_allowed": True, "trade_block_reason": ""}

        with mock.patch.object(bridge, "build_envelope", never_degrades):
            with self.assertRaises(AssertionError):
                self.validate._degrade_on_engine_error()

    def test_broken_idempotency_is_caught(self) -> None:
        from auction_omni import intents

        real_begin = intents.IntentLedger.begin

        def always_allow(self, *args, **kwargs):
            return True, real_begin(self, *args, **kwargs)[1]

        with mock.patch.object(intents.IntentLedger, "begin", always_allow):
            with self.assertRaises(AssertionError):
                self.validate._intent_idempotent()

    def test_broken_reconcile_is_caught(self) -> None:
        from auction_omni import intents

        with mock.patch.object(intents, "reconcile_balance", lambda *a, **k: {"verdict": "matched"}):
            with self.assertRaises(AssertionError):
                self.validate._reconcile()


if __name__ == "__main__":
    unittest.main()
