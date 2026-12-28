"""视觉门控：帧差、黑屏、粗判盘面。"""
from __future__ import annotations

import numpy as np

from auction_omni import const, vision_gate


def _frame(value: int = 30, w: int = 320, h: int = 180) -> np.ndarray:
    return np.full((h, w, 3), value, dtype=np.uint8)


def test_frame_diff_gate_skips_identical_frames():
    gate = vision_gate.FrameDiffGate()
    img = _frame(40)
    assert gate.has_changed(img) is True       # 第一帧必须算"变了"
    assert gate.has_changed(_frame(40)) is False
    assert gate.has_changed(_frame(200)) is True
    assert gate.stats["checked"] == 3 and gate.stats["skipped"] == 1


def test_frame_diff_gate_treats_missing_frame_as_changed():
    gate = vision_gate.FrameDiffGate()
    assert gate.has_changed(None) is True
    assert gate.has_changed([]) is True


def test_is_screen_black():
    assert vision_gate.is_screen_black(_frame(2)) is True
    assert vision_gate.is_screen_black(_frame(60)) is False
    assert vision_gate.is_screen_black(None) is True


def test_quick_board_stats_detects_board_like_and_dark():
    w, h = 1920, 1080
    dark = np.full((h, w, 3), 12, dtype=np.uint8)
    stats = vision_gate.quick_board_stats(dark, const.ROI_BOARD,
                                          rows=const.BOARD_ROWS, cols=const.BOARD_COLS)
    assert stats is not None and stats.looks_like_board is False

    bright = np.zeros((h, w, 3), dtype=np.uint8)
    x1, y1, x2, y2 = const.ROI_BOARD
    bright[y1:y2, x1:x2] = (180, 120, 40)     # 金橙色块
    stats2 = vision_gate.quick_board_stats(bright, const.ROI_BOARD,
                                           rows=const.BOARD_ROWS, cols=const.BOARD_COLS)
    assert stats2 is not None
    assert stats2.cells == const.BOARD_ROWS * const.BOARD_COLS
    assert stats2.looks_like_board is True


def test_quick_board_stats_returns_none_for_tiny_frame():
    tiny = _frame(50, w=40, h=20)
    assert vision_gate.quick_board_stats(tiny, const.ROI_BOARD, rows=3, cols=4) is None
