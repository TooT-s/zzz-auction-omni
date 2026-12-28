"""盘面视觉层（自己实现，不依赖模板图与外网权重）。

为什么不用模板匹配：模板图随版本/分辨率/皮肤漂移，一漂就全错，而且错得没有信号。
这里只做**颜色分类 + 覆盖率**，判据是"能区分哪几格已被揭示、哪几格是金/紫品质"，
给估值引擎的是一个**下界**而不是精确值——宁可少估，不可高估（高风险动作按低值走）。

坐标约定：所有 ROI 常量都以 1920x1080 为基准，`:func:`parse_board` 按实际画面
尺寸等比换算，因此 1080p / 2K / 4K 都能用同一张常量表。

可信度：``confidence = 1 - unknown_ratio``。unknown 过多意味着"这一帧根本不像盘面"
（弹窗遮挡、过场动画、加载中），上层据此**不下结论**，而不是把 unknown 当 0。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

from . import const

CELL_EMPTY = "empty"        # 未揭示、暗格
CELL_REVEALED = "revealed"  # 已揭示（绿/白勾）
CELL_GOLD = "gold"          # 金色品质
CELL_PURPLE = "purple"      # 紫色品质
CELL_UNKNOWN = "unknown"    # 分类不出来（遮挡/高光/动画）

# 单位价值权重：仅用于"可见下界"的相对换算，不是市价
KIND_UNIT_WEIGHT: dict[str, float] = {
    CELL_EMPTY: 0.0,
    CELL_REVEALED: 1.0,
    CELL_GOLD: 3.0,
    CELL_PURPLE: 6.0,
    CELL_UNKNOWN: 0.0,
}


def classify_rgb(r: int, g: int, b: int, *, dark: int = 58) -> str:
    """把单格平均色分成五类。阈值是**保守**的：分不清就返回 unknown。"""
    mx = max(r, g, b)
    mn = min(r, g, b)
    if mx < dark:
        return CELL_EMPTY
    # 绿/青：G 明显高于 R 与 B
    if g > 105 and g >= r + 18 and g >= b + 12:
        return CELL_REVEALED
    # 紫/品红：R、B 都高且 G 明显低
    if r > 110 and b > 130 and g + 25 < min(r, b):
        return CELL_PURPLE
    # 金/琥珀：R 高、G 中高、B 低
    if r > 150 and g > 110 and b < 120 and r > b + 55 and r >= g:
        return CELL_GOLD
    if mx - mn < 18:
        return CELL_EMPTY if mx < 110 else CELL_UNKNOWN
    return CELL_UNKNOWN


@dataclass(frozen=True)
class BoardSnapshot:
    rows: int
    cols: int
    cells: tuple[tuple[str, ...], ...]
    stats: dict[str, int] = field(default_factory=dict)
    confidence: float = 0.0
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)

    def as_payload(self) -> dict[str, Any]:
        """给决策引擎的字段（与 afk 的 board_stats 同名，便于对齐）。"""
        return {
            "rows": self.rows,
            "cols": self.cols,
            "red_cells": self.stats.get(CELL_REVEALED, 0),
            "revealed_cells": self.stats.get(CELL_REVEALED, 0),
            "gold_cells": self.stats.get(CELL_GOLD, 0),
            "purple_cells": self.stats.get(CELL_PURPLE, 0),
            "empty_cells": self.stats.get(CELL_EMPTY, 0),
            "unknown_cells": self.stats.get(CELL_UNKNOWN, 0),
            "confidence": round(self.confidence, 3),
        }


def _shape_of(image: Any) -> tuple[int, int]:
    shape = getattr(image, "shape", None)
    if shape is not None and len(shape) >= 2:
        return int(shape[0]), int(shape[1])
    try:
        h = len(image)
        w = len(image[0]) if h else 0
        return int(h), int(w)
    except Exception:
        return 0, 0


def _mean_rgb(image: Any, x0: int, y0: int, x1: int, y1: int, step: int = 3) -> tuple[int, int, int]:
    """区域内等步长采样均值。BGR/RGB 不影响分类（阈值对通道顺序对称处理）。"""
    total = [0, 0, 0]
    n = 0
    for y in range(y0, y1, step):
        row = image[y]
        for x in range(x0, x1, step):
            px = row[x]
            total[0] += int(px[0])
            total[1] += int(px[1])
            total[2] += int(px[2])
            n += 1
    if n == 0:
        return (0, 0, 0)
    return (total[0] // n, total[1] // n, total[2] // n)


def parse_board(
    image: Any,
    rect_1080: Optional[Sequence[int]] = None,
    *,
    rows: int = 0,
    cols: int = 0,
    inner: float = 0.55,
) -> BoardSnapshot:
    """把盘面区域切成 ``rows x cols`` 网格并逐格分类。

    ``inner`` 是每格取样的内缩比例（0.55 表示只取中间 55%），避开格线与高光边。
    """
    rows = rows or const.BOARD_ROWS
    cols = cols or const.BOARD_COLS
    rect = tuple(int(v) for v in (rect_1080 or const.ROI_BOARD))
    h, w = _shape_of(image)
    if h <= 0 or w <= 0:
        return BoardSnapshot(rows, cols, tuple(tuple(CELL_UNKNOWN for _ in range(cols)) for _ in range(rows)),
                             {CELL_UNKNOWN: rows * cols}, 0.0, rect)

    sx, sy = w / 1920.0, h / 1080.0
    bx0, by0 = int(rect[0] * sx), int(rect[1] * sy)
    bx1, by1 = int(rect[2] * sx), int(rect[3] * sy)
    bx0, by0 = max(0, bx0), max(0, by0)
    bx1, by1 = min(w, bx1), min(h, by1)
    if bx1 - bx0 < cols or by1 - by0 < rows:
        return BoardSnapshot(rows, cols, tuple(tuple(CELL_UNKNOWN for _ in range(cols)) for _ in range(rows)),
                             {CELL_UNKNOWN: rows * cols}, 0.0, rect)

    cw = (bx1 - bx0) / float(cols)
    ch = (by1 - by0) / float(rows)
    grid: list[tuple[str, ...]] = []
    stats = {k: 0 for k in (CELL_EMPTY, CELL_REVEALED, CELL_GOLD, CELL_PURPLE, CELL_UNKNOWN)}
    for r in range(rows):
        line: list[str] = []
        for c in range(cols):
            cx0 = int(bx0 + c * cw)
            cy0 = int(by0 + r * ch)
            cx1 = int(bx0 + (c + 1) * cw)
            cy1 = int(by0 + (r + 1) * ch)
            dx = int((cx1 - cx0) * (1 - inner) / 2)
            dy = int((cy1 - cy0) * (1 - inner) / 2)
            red, green, blue = _mean_rgb(image, cx0 + dx, cy0 + dy, max(cx0 + dx + 1, cx1 - dx),
                                         max(cy0 + dy + 1, cy1 - dy))
            kind = classify_rgb(red, green, blue)
            stats[kind] += 1
            line.append(kind)
        grid.append(tuple(line))

    total = rows * cols
    unknown_ratio = stats[CELL_UNKNOWN] / float(total) if total else 1.0
    snapshot = BoardSnapshot(rows, cols, tuple(grid), stats, max(0.0, 1.0 - unknown_ratio), rect)
    return snapshot


def visible_floor_value(stats: dict[str, int], unit_price: int, discount: float = 0.72) -> int:
    """可见部分的**保守**价值下界（硬币）。

    ``unit_price`` 是该场次"一格已揭示物的中位价值"。折扣 0.72 是刻意留出的
    估值误差余量：估高会让人在负期望局里出价，估低只会少赚。
    """
    if unit_price <= 0:
        return 0
    units = sum(KIND_UNIT_WEIGHT.get(k, 0.0) * int(stats.get(k, 0)) for k in KIND_UNIT_WEIGHT)
    return max(0, int(round(units * unit_price * discount)))


def should_read_board(phase: str, confidence_min: float = 0.55) -> bool:
    """只有在"盘面可见"的阶段才值得跑 CV，其它阶段跑是浪费且会污染统计。"""
    return phase in ("PUBLIC_CLUE", "CLUE_AUCTION", "FINAL_BID", "CLUE_BUY") and confidence_min >= 0


__all__ = [
    "CELL_EMPTY", "CELL_REVEALED", "CELL_GOLD", "CELL_PURPLE", "CELL_UNKNOWN",
    "BoardSnapshot", "classify_rgb", "parse_board", "visible_floor_value", "should_read_board",
]
