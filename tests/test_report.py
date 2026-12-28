"""事件汇总（``auction_omni.report`` + ``scripts/calibrate.py``）测试。

要点：分位数口径、缺失率的定义（分母是决策轮，不是事件总数）、坏行不许让整份
汇总消失——这三条直接决定"要不要打开 timing_gate"，错了就是在拿没标定的数字赌钱。
"""

from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from auction_omni import report

ROOT = Path(__file__).resolve().parents[1]


def _load_calibrate():
    spec = importlib.util.spec_from_file_location("calibrate_under_test", ROOT / "scripts" / "calibrate.py")
    if spec is None or spec.loader is None:  # pragma: no cover
        raise RuntimeError("无法加载 scripts/calibrate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestQuantile(unittest.TestCase):
    def test_empty_and_single(self) -> None:
        self.assertEqual(report.quantile([], 0.5), 0.0)
        self.assertEqual(report.quantile([7], 0.95), 7.0)

    def test_interpolates(self) -> None:
        self.assertEqual(report.quantile([1, 2, 3], 0.5), 2.0)
        self.assertEqual(report.quantile([0, 10], 0.25), 2.5)
        self.assertAlmostEqual(report.quantile(range(1, 101), 0.95), 95.05, places=2)

    def test_clamps_q(self) -> None:
        self.assertEqual(report.quantile([1, 2, 3], -5), 1.0)
        self.assertEqual(report.quantile([1, 2, 3], 9), 3.0)


class TestSummarize(unittest.TestCase):
    def test_empty_event_stream(self) -> None:
        out = report.summarize([])
        self.assertEqual(out["total_events"], 0)
        self.assertEqual(out["countdown"]["missing_rate"], 0.0)
        self.assertEqual(out["timing"]["decisions"], 0)
        self.assertEqual(out["perf"]["total"]["p50"], 0.0)

    def test_counts_and_perf(self) -> None:
        events = [
            {"kind": "perf", "capture": 10, "ocr": 40, "board": 50, "decide": 5, "bridge": 3, "act": 2, "total_ms": 110},
            {"kind": "perf", "capture": 20, "ocr": 60, "board": 70, "decide": 6, "bridge": 4, "act": 1, "total_ms": 161},
            {"kind": "final_plan", "countdown_sec": 8},
            {"kind": "final_plan", "seconds_left": 4},
            {"kind": "timing_defer", "countdown_sec": 12},
            {"kind": "guard_block", "reason": "cooldown"},
            {"kind": "guard_block", "reason": "cooldown"},
            {"kind": "guard_block", "reason": "cap"},
        ]
        out = report.summarize(events)
        self.assertEqual(out["total_events"], 8)
        self.assertEqual(out["perf"]["stages"]["ocr"]["p50"], 50.0)
        # [40, 60] 的 p95 = 40 + 0.95×(60−40) = 59.0（线性插值，不是取最大值）
        self.assertEqual(out["perf"]["stages"]["ocr"]["p95"], 59.0)
        # 汇总里统一保留 1 位小数（110 + 0.95×51 = 158.45 → 158.4）
        self.assertEqual(out["perf"]["total"]["p95"], 158.4)
        self.assertEqual(out["timing"]["decisions"], 3)
        self.assertEqual(out["countdown"]["samples"], 3)
        self.assertEqual(out["countdown"]["missing"], 0)
        self.assertEqual(out["countdown"]["hist"], {4: 1, 8: 1, 12: 1})
        self.assertEqual(out["timing"]["defer"], 1)
        self.assertEqual(out["timing"]["deferred_seconds"], [12])
        self.assertEqual(out["guard_blocks"], {"cooldown": 2, "cap": 1})

    def test_missing_rate_uses_decisions_as_denominator(self) -> None:
        events = [
            {"kind": "final_plan"},                      # 没读到倒计时
            {"kind": "final_plan", "countdown_sec": 9},
            {"kind": "bid_attempt", "seconds_left": None},  # 显式 None 也算缺失
            {"kind": "perf", "total_ms": 100},            # 不是决策轮，不进分母
        ]
        out = report.summarize(events)
        self.assertEqual(out["timing"]["decisions"], 3)
        self.assertEqual(out["countdown"]["missing"], 2)
        self.assertAlmostEqual(out["countdown"]["missing_rate"], 0.667, places=3)

    def test_skips_non_dict_and_missing_kind(self) -> None:
        out = report.summarize([{"no_kind": 1}, "junk", None, {"kind": "click"}])
        self.assertEqual(out["total_events"], 1)
        self.assertEqual(out["kinds"], {"click": 1})


class TestCalibrateCli(unittest.TestCase):
    def test_tolerates_broken_lines(self) -> None:
        cal = _load_calibrate()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            path.write_text(
                json.dumps({"kind": "final_plan", "countdown_sec": 5}, ensure_ascii=False) + "\n"
                + '{"kind": "final_plan", "countdown_sec": 5\n'   # 半行
                + "[1,2,3]\n"
                + json.dumps({"kind": "perf", "total_ms": 90}) + "\n",
                encoding="utf-8",
            )
            rows, bad = cal._load(path)
        self.assertEqual(len(rows), 2)
        self.assertEqual(bad, 2)
        self.assertEqual(report.summarize(rows)["countdown"]["samples"], 1)

    def test_missing_file_is_reported_not_raised(self) -> None:
        cal = _load_calibrate()
        with tempfile.TemporaryDirectory() as tmp:
            rows, bad = cal._load(Path(tmp) / "nope.jsonl")
        self.assertEqual((rows, bad), ([], 0))


if __name__ == "__main__":
    unittest.main()
