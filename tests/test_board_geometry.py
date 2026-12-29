"""盘面几何判据：网格随阶段切换、实/虚线边框、灰白未揭示块、贯穿暗缝。"""
from __future__ import annotations

from auction_omni import board, const


def _canvas(w: int = 60, h: int = 60, rgb: tuple[int, int, int] = (20, 20, 24)):
    return [[rgb for _ in range(w)] for _ in range(h)]


def _fill(img, rect, rgb):
    x1, y1, x2, y2 = rect
    for y in range(y1, y2):
        row = img[y]
        for x in range(x1, x2):
            row[x] = rgb


def test_grid_for_phase_switches_between_selection_and_auction_board():
    """3x4 是"选 12 格"界面；拍卖盘面是 10x12。用错网格会让每格跨三格、全落 unknown。"""
    assert board.grid_for_phase("FINAL_BID", const.BOARD_ROWS, const.BOARD_COLS) == (10, 12)
    assert board.grid_for_phase("CLUE_BUY", const.BOARD_ROWS, const.BOARD_COLS) == (10, 12)
    assert board.grid_for_phase("LOBBY", const.BOARD_ROWS, const.BOARD_COLS) == (3, 4)
    # 显式配置过就尊重配置，不强行覆盖
    assert board.grid_for_phase("FINAL_BID", 5, 6) == (5, 6)


def test_classify_border_thresholds():
    assert board.classify_border(0.05, 0.90) == "solid"
    assert board.classify_border(0.08, 0.75) == "solid"
    assert board.classify_border(0.20, 0.50) == "dashed"
    assert board.classify_border(0.14, 0.60) == "dashed"
    assert board.classify_border(0.11, 0.70) == "unknown"


def test_border_stats_separates_solid_from_dashed():
    solid = [[(200, 200, 200) for _ in range(60)] for _ in range(60)]
    rel_std, ratio = board.border_stats(solid, 0, 0, 60, 60)
    assert rel_std < 0.02 and ratio > 0.99
    # 隔一格一个亮点 = 虚线：方差抬高、最暗值掉下来
    dashed = [[((210, 210, 210) if (x // 2) % 2 == 0 else (30, 30, 30)) for x in range(60)]
              for _ in range(60)]
    rel_std2, ratio2 = board.border_stats(dashed, 0, 0, 60, 60)
    assert rel_std2 > rel_std * 3
    assert ratio2 < 0.25
    assert board.classify_border(rel_std2, ratio2) == "dashed"


def test_gray_mass_and_seam_ratio_are_bounded():
    white = [[(215, 215, 215) for _ in range(40)] for _ in range(40)]
    assert board.gray_mass(white, 0, 0, 40, 40) > 0.95
    dark = [[(12, 12, 12) for _ in range(40)] for _ in range(40)]
    assert board.gray_mass(dark, 0, 0, 40, 40) == 0.0
    assert board.seam_dark_ratio(dark, 0, 0, 40, 40) == 1.0
    assert board.seam_dark_ratio(white, 0, 0, 40, 40) == 0.0


def test_parse_board_reports_border_and_unrevealed_counts():
    img = [[(215, 215, 215) for _ in range(1920)] for _ in range(1080)]
    snap = board.parse_board(img, const.ROI_BOARD, rows=2, cols=2)
    payload = snap.as_payload()
    assert payload["rows"] == 2 and payload["cols"] == 2
    # 全灰白底 → 四格都判未揭示
    assert payload["unrevealed_cells"] == 4
    assert payload["unrevealed_ratio"] == 1.0
    assert (payload["solid_cells"] + payload["dashed_cells"]
            + payload["border_unknown_cells"]) == 4
