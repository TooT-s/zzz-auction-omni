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
    borders: tuple[tuple[str, ...], ...] = ()
    unrevealed: tuple[tuple[bool, ...], ...] = ()

    def as_payload(self) -> dict[str, Any]:
        """给决策引擎的字段（与 afk 的 board_stats 同名，便于对齐）。"""
        flat_borders = [b for row in self.borders for b in row]
        flat_unrev = [u for row in self.unrevealed for u in row]
        total = self.rows * self.cols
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
            # 边框判据：虚线 1×1 是"轮廓未知的占位格"，不能当已知单格算价值
            "solid_cells": flat_borders.count("solid"),
            "dashed_cells": flat_borders.count("dashed"),
            "border_unknown_cells": flat_borders.count("unknown"),
            "unrevealed_cells": sum(1 for u in flat_unrev if u),
            "unrevealed_ratio": round((sum(1 for u in flat_unrev if u) / total) if total else 1.0, 3),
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
    borders: list[tuple[str, ...]] = []
    unrevealed_grid: list[tuple[bool, ...]] = []
    stats = {k: 0 for k in (CELL_EMPTY, CELL_REVEALED, CELL_GOLD, CELL_PURPLE, CELL_UNKNOWN)}
    for r in range(rows):
        line: list[str] = []
        border_row: list[str] = []
        unrevealed_row: list[bool] = []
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
            rel_std, mn_over_mx = border_stats(image, cx0, cy0, cx1, cy1)
            border = classify_border(rel_std, mn_over_mx)
            grey = gray_mass(image, cx0 + dx, cy0 + dy,
                             max(cx0 + dx + 1, cx1 - dx), max(cy0 + dy + 1, cy1 - dy))
            stats[kind] += 1
            border_row.append(border)
            # 灰白底 ≥60% = 未揭示格（wovp vision.py:470-479 的判据）。
            # 不再要求颜色分类同时是 EMPTY：未揭示块常常亮到 classify_rgb 判 unknown。
            unrevealed_row.append(bool(grey >= 0.60))
            line.append(kind)
        grid.append(tuple(line))
        borders.append(tuple(border_row))
        unrevealed_grid.append(tuple(unrevealed_row))

    total = rows * cols
    unknown_ratio = stats[CELL_UNKNOWN] / float(total) if total else 1.0
    snapshot = BoardSnapshot(rows, cols, tuple(grid), stats, max(0.0, 1.0 - unknown_ratio), rect,
                             tuple(borders), tuple(unrevealed_grid))
    return snapshot


AUCTION_PHASES = ("FINAL_BID", "CLUE_BUY", "CLUE_AUCTION", "PUBLIC_CLUE")

# 终拍专用的画面关键词。引擎（Rust）判阶段用的是它自己的特征，真机上终拍页在
# **开局后第 4 回合**就出现了，而引擎要等到「最终出价」被它认出来才切阶段：
# 19:50 屏幕已写「最终出价 01:00」，events 到 19:51:14 才出现 phase=FINAL_BID，
# 期间少则 1 次、多则整局都出不了价。这里用画面文本兜底，只做单向升级。
FINAL_BID_WORDS = ("最终出价", "最终拍卖", "最终落槌")


def override_phase(phase: str, texts: Any) -> tuple[str, str]:
    """把引擎判出的阶段按画面文本单向升级到 FINAL_BID。

    返回 ``(新阶段, 依据)``；没升级时依据是空串。只升不降：画面写着终拍而引擎
    说 CLUE_BUY，一定是引擎滞后（终拍页不会有线索卡）。
    """
    current = str(phase or "")
    if current == "FINAL_BID":
        return current, ""
    joined = "".join(str(text or "") for text in (texts or ()))
    for word in FINAL_BID_WORDS:
        if word in joined:
            return "FINAL_BID", f"screen:{word}"
    return current, ""


def grid_for_phase(phase: Optional[str], rows: int, cols: int) -> tuple[int, int]:
    """按阶段选网格：拍卖盘面 10×12，选格界面 3×4。

    ``const.BOARD_ROWS/COLS``（3×4）是"选 12 格"界面的格子；拍卖盘面是 120 格。
    真机上 ``cells=0`` 的一半原因就是拿 3×4 的网格去盖 10×12 的盘面：每格跨了
    3 个真实格，均值把边界抹平，分类全落 unknown。配置显式改过就以配置为准。
    """
    r, c = int(rows), int(cols)
    if str(phase or "") in AUCTION_PHASES and r == const.BOARD_ROWS and c == const.BOARD_COLS:
        return const.AUCTION_BOARD_ROWS, const.AUCTION_BOARD_COLS
    return r, c


def _luma(px: Any) -> float:
    return 0.114 * int(px[0]) + 0.587 * int(px[1]) + 0.299 * int(px[2])


def border_stats(image: Any, cx0: int, cy0: int, cx1: int, cy1: int, ring: int = 2) -> tuple[float, float]:
    """格子边框的 (rel_std, mn/mx)。

    ``rel_std = std/mean`` 区分实线与虚线：实线亮度沿整圈基本一致（0.03–0.08），
    虚线有断口 → 方差抬高（>0.13）；断口里是深色底，``mn/mx`` 同时掉到 ≤0.62。
    分档阈值取自 WKXiaoZe hud_app/vision_ocr.py:659-671 的实测值。
    """
    vals: list[float] = []
    ring = max(1, int(ring))
    for y in range(cy0, cy1):
        for x in list(range(cx0, cx0 + ring)) + list(range(max(cx0, cx1 - ring), cx1)):
            try:
                vals.append(_luma(image[y][x]))
            except Exception:
                continue
    for x in range(cx0, cx1):
        for y in list(range(cy0, cy0 + ring)) + list(range(max(cy0, cy1 - ring), cy1)):
            try:
                vals.append(_luma(image[y][x]))
            except Exception:
                continue
    if not vals:
        return 0.0, 1.0
    mean = sum(vals) / len(vals)
    std = (sum((v - mean) ** 2 for v in vals) / len(vals)) ** 0.5
    rel_std = std / mean if mean > 1e-6 else 1.0
    mn_over_mx = min(vals) / max(vals) if max(vals) > 1e-6 else 1.0
    return rel_std, mn_over_mx


def classify_border(rel_std: float, mn_over_mx: float) -> str:
    """solid / dashed / unknown —— 判据见 :func:`border_stats`。"""
    if rel_std <= 0.10 and mn_over_mx > 0.72:
        return "solid"
    if rel_std > 0.13 and mn_over_mx <= 0.62:
        return "dashed"
    return "unknown"


def gray_mass(image: Any, cx0: int, cy0: int, cx1: int, cy1: int, step: int = 2) -> float:
    """灰白像素占比：未揭示格是一整块灰白底（≥0.60），已揭示格有图标/颜色。"""
    n = 0
    hits = 0
    for y in range(cy0, cy1, step):
        row = image[y]
        for x in range(cx0, cx1, step):
            try:
                px = row[x]
            except Exception:
                continue
            r, g, b = int(px[0]), int(px[1]), int(px[2])
            n += 1
            mx, mn = max(r, g, b), min(r, g, b)
            if mx - mn < 18 and 150 <= mx <= 246:
                hits += 1
    return hits / n if n else 0.0


def seam_dark_ratio(image: Any, x0: int, y0: int, x1: int, y1: int, band: int = 2,
                    dark: int = 70) -> float:
    """两格之间那条缝的"贯穿暗度"。

    真实相邻盒之间有整条深色缝（≈1.00）；同一个动态图标内部的黑色轮廓只在局部
    （0.06–0.66）。上层据它判断"这两格是不是同一个物体"，再决定是否合并。
    """
    n = 0
    dark_n = 0
    band = max(1, int(band))
    for y in range(y0, y1):
        for d in range(band):
            try:
                px = image[y][x0 + d]
            except Exception:
                continue
            n += 1
            if max(int(px[0]), int(px[1]), int(px[2])) < dark:
                dark_n += 1
    return dark_n / n if n else 0.0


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
