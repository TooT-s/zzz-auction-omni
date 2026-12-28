"""时延测量（auction_omni.timing）的确定性测试。

所有测试注入假时钟，不依赖真实 sleep：分段耗时的断言必须能算出精确值，
否则"p99 < 1s"这类验收会被测量工具自身的抖动污染。
"""

from __future__ import annotations

import unittest

from auction_omni import timing


class FakeClock:
    """按预设时刻依次出数；用完就停在最后一个值，避免 StopIteration 掩盖测试错误。"""

    def __init__(self, marks: list[float]) -> None:
        self._marks = list(marks)
        self._last = self._marks[-1] if self._marks else 0.0

    def __call__(self) -> float:
        if self._marks:
            self._last = self._marks.pop(0)
        return self._last


class TestStageTimer(unittest.TestCase):
    def setUp(self) -> None:
        # 时刻（秒）：0 → 0.010 → 0.040 → 0.090 → 0.190
        self.timer = timing.StageTimer(clock=FakeClock([0.0, 0.010, 0.040, 0.090, 0.190]))

    def test_spans_are_differences_between_adjacent_marks(self) -> None:
        for name in ("capture", "ocr", "board", "decide"):
            self.timer.mark(name)
        self.assertEqual(timing.format_ms(self.timer.span_ms("capture")), 10)
        self.assertEqual(timing.format_ms(self.timer.span_ms("ocr")), 30)
        self.assertEqual(timing.format_ms(self.timer.span_ms("board")), 50)
        self.assertEqual(timing.format_ms(self.timer.span_ms("decide")), 100)
        self.assertEqual(timing.format_ms(self.timer.total_ms()), 190)

    def test_report_fills_every_stage_even_unmeasured_ones(self) -> None:
        self.timer.mark("capture")
        report = self.timer.report()
        # 键集合稳定：日志消费方不该为"这一轮没测到 board"写分支
        for name in timing.STAGES:
            self.assertIn(name, report)
            self.assertIsInstance(report[name], int)
        self.assertEqual(report["board"], 0)
        self.assertEqual(report["total_ms"], 10)

    def test_unknown_stage_is_zero_not_error(self) -> None:
        self.timer.mark("capture")
        self.assertEqual(self.timer.span_ms("act"), 0.0)


class TestBudgetVerdict(unittest.TestCase):
    def test_three_states(self) -> None:
        self.assertEqual(timing.budget_verdict(500)[0], "ok")
        self.assertEqual(timing.budget_verdict(850)[0], "warn")
        self.assertEqual(timing.budget_verdict(1200)[0], "over")

    def test_product_codes_are_stable_strings(self) -> None:
        # 这些字符串会进 events.jsonl，改名等于改日志契约
        self.assertEqual({timing.budget_verdict(x)[0] for x in (1, 900, 99999)},
                         {"ok", "warn", "over"})

    def test_zero_target_disables_judgement(self) -> None:
        verdict, note = timing.budget_verdict(99999, target_ms=0)
        self.assertEqual(verdict, "ok")
        self.assertEqual(note, "未设预算")

    def test_boundary_is_inclusive_of_target(self) -> None:
        # 恰好等于预算不算超
        self.assertEqual(timing.budget_verdict(1000, target_ms=1000)[0], "warn")
        self.assertEqual(timing.budget_verdict(1000.5, target_ms=1000)[0], "over")


class TestFormatMs(unittest.TestCase):
    def test_clamps_negative_and_nan(self) -> None:
        self.assertEqual(timing.format_ms(-5), 0)
        self.assertEqual(timing.format_ms(float("nan")), 0)
        self.assertEqual(timing.format_ms(12.6), 13)


if __name__ == "__main__":
    unittest.main()
