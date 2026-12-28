"""盘面视觉层：分类阈值、网格换算、保守估值。"""
from __future__ import annotations

from auction_omni import board, const


def _canvas(w: int = 1920, h: int = 1080, rgb: tuple[int, int, int] = (20, 20, 24)):
    return [[rgb for _ in range(w)] for _ in range(h)]


def _fill(img, rect, rgb):
    x1, y1, x2, y2 = rect
    for y in range(y1, y2):
        row = img[y]
        for x in range(x1, x2):
            row[x] = rgb


def test_classify_rgb_covers_five_kinds():
    assert board.classify_rgb(18, 18, 20) == board.CELL_EMPTY
    assert board.classify_rgb(70, 190, 120) == board.CELL_REVEALED
    assert board.classify_rgb(200, 160, 40) == board.CELL_GOLD
    assert board.classify_rgb(150, 60, 200) == board.CELL_PURPLE
    # 灰白：区分不出含义时必须给 unknown，而不是猜成 empty
    assert board.classify_rgb(170, 170, 172) == board.CELL_UNKNOWN


def test_parse_board_reads_grid_and_confidence():
    img = _canvas()
    x1, y1, x2, y2 = const.ROI_BOARD
    cw = (x2 - x1) / const.BOARD_COLS
    ch = (y2 - y1) / const.BOARD_ROWS
    # 第 0 行第 0 列画成绿色（已揭示），第 0 行第 1 列画成金色
    _fill(img, (int(x1 + 1), int(y1 + 1), int(x1 + cw - 1), int(y1 + ch - 1)), (70, 190, 120))
    _fill(img, (int(x1 + cw + 1), int(y1 + 1), int(x1 + 2 * cw - 1), int(y1 + ch - 1)), (205, 160, 40))

    snap = board.parse_board(img, const.ROI_BOARD)

    assert snap.rows == const.BOARD_ROWS and snap.cols == const.BOARD_COLS
    assert snap.cells[0][0] == board.CELL_REVEALED
    assert snap.cells[0][1] == board.CELL_GOLD
    assert snap.cells[0][2] == board.CELL_EMPTY
    assert 0.0 <= snap.confidence <= 1.0
    payload = snap.as_payload()
    assert payload["revealed_cells"] == 1 and payload["gold_cells"] == 1
    assert payload["rows"] * payload["cols"] == sum(
        payload[k] for k in ("red_cells", "gold_cells", "purple_cells", "empty_cells", "unknown_cells")
    )


def test_parse_board_scales_roi_to_actual_resolution():
    # 2K 画面：同一张 1080p 基准 ROI 必须被等比放大，否则会读到画面外/错位
    img = _canvas(2560, 1440)
    x1, y1, x2, y2 = const.ROI_BOARD
    sx, sy = 2560 / 1920.0, 1440 / 1080.0
    # 整格涂满（不是只涂角落）：取样只取格子中间 55%，涂小了会抽样不到
    cw = (x2 - x1) * sx / const.BOARD_COLS
    ch = (y2 - y1) * sy / const.BOARD_ROWS
    _fill(img, (int(x1 * sx), int(y1 * sy), int(x1 * sx + cw), int(y1 * sy + ch)), (150, 60, 200))
    snap = board.parse_board(img, const.ROI_BOARD, rows=3, cols=4)
    assert snap.cells[0][0] == board.CELL_PURPLE


def test_empty_image_is_unknown_not_zero_value():
    snap = board.parse_board([], const.ROI_BOARD)
    assert snap.confidence == 0.0
    assert snap.as_payload()["unknown_cells"] == const.BOARD_ROWS * const.BOARD_COLS
    assert board.visible_floor_value(snap.stats, 100_000) == 0


def test_visible_floor_value_is_conservative_and_monotonic():
    low = {board.CELL_REVEALED: 1, board.CELL_GOLD: 0, board.CELL_PURPLE: 0}
    high = {board.CELL_REVEALED: 1, board.CELL_GOLD: 1, board.CELL_PURPLE: 0}
    v_low = board.visible_floor_value(low, 100_000)
    v_high = board.visible_floor_value(high, 100_000)
    assert 0 < v_low < 100_000          # 折扣必须真的打折，不能等于满值
    assert v_high > v_low
    assert board.visible_floor_value(low, 0) == 0
    assert board.visible_floor_value(low, 100_000, discount=1.0) == 100_000


def test_should_read_board_only_in_board_phases():
    assert board.should_read_board("FINAL_BID")
    assert board.should_read_board("CLUE_AUCTION")
    assert not board.should_read_board("LOBBY")
    assert not board.should_read_board("SETTLEMENT")
