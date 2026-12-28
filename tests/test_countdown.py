"""倒计时解析（``engine.onedragon_vision.countdown_from_rows``）测试。

为什么要单测这层：设计稿 §5.5 的出手时机完全依赖这个数字，而它又来自最容易读错的
一小块 ROI。这里钉死三条：取不到就是 ``None``（不许当 0）、ROI 外的数字不认、
不同分辨率要先折算回 1920x1080 基准。
"""

from __future__ import annotations

import unittest

from auction_omni.engine import onedragon_vision as ov


def _row(text: str, x: int, y: int) -> ov.OcrRow:
    return ov.OcrRow(text, x, y)


class TestParseCountdownSeconds(unittest.TestCase):
    def test_plain_digits(self) -> None:
        self.assertEqual(ov.parse_countdown_seconds("12"), 12)
        self.assertEqual(ov.parse_countdown_seconds(" 7 "), 7)
        self.assertEqual(ov.parse_countdown_seconds("0"), 0)

    def test_embedded_in_sentence(self) -> None:
        self.assertEqual(ov.parse_countdown_seconds("剩余 8 秒"), 8)
        self.assertEqual(ov.parse_countdown_seconds("仅剩9"), 9)

    def test_rejects_out_of_range_and_garbage(self) -> None:
        self.assertIsNone(ov.parse_countdown_seconds("61"))
        self.assertIsNone(ov.parse_countdown_seconds("123"))
        self.assertIsNone(ov.parse_countdown_seconds(""))
        self.assertIsNone(ov.parse_countdown_seconds(None))
        self.assertIsNone(ov.parse_countdown_seconds("即将开始"))


class TestCountdownFromRows(unittest.TestCase):
    def test_reads_number_inside_roi(self) -> None:
        rows = [_row("15", 930, 40), _row("3,100,000", 1500, 300)]
        self.assertEqual(ov.countdown_from_rows(rows), 15)

    def test_ignores_rows_outside_roi(self) -> None:
        # 同尺寸但位置在 ROI 外：一个在左上角，一个在盘面中间
        rows = [_row("9", 100, 40), _row("9", 930, 500)]
        self.assertIsNone(ov.countdown_from_rows(rows))

    def test_scales_from_4k_to_base(self) -> None:
        # 3840x2160 截图里 x=1820,y=40 折算回 1920x1080 就是 910,20（ROI 左上角）
        rows = [_row("6", 1830, 50)]
        self.assertEqual(ov.countdown_from_rows(rows, image_size=(3840, 2160)), 6)

    def test_picks_nearest_to_roi_centre(self) -> None:
        rows = [_row("4", 912, 22), _row("7", 1005, 96)]
        self.assertEqual(ov.countdown_from_rows(rows), 7)  # 后者更靠中心

    def test_missing_or_invalid_input(self) -> None:
        self.assertIsNone(ov.countdown_from_rows([]))
        self.assertIsNone(ov.countdown_from_rows([_row("12", 930, 40)], image_size=(0, 0)))
        self.assertIsNone(ov.countdown_from_rows([_row("12", 930, 40)], image_size=(1920,)))


if __name__ == "__main__":
    unittest.main()
