"""盘面「未揭示度」+ 线索选购排序 + 场次反推（纯规则，不猜金额）。

真机与攻略一致的三条事实（来源见 docs/12 与本轮对话）：
1. 白块 = 只显示轮廓、品质与品类都未揭晓；有色块 = 至少知道品质。
2. 未揭示块越少，界面估值区间越可信：≤2 高、3~8 中、>8 低（且实际值常高于预估）。
3. 线索单价可反推场次：≥5500 富豪场，1500~4500 新贵场（大众场更低）。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

try:
    import numpy as np  # type: ignore
except Exception:  # pragma: no cover
    np = None  # type: ignore

# 稀有度/信息量的排序权重：轮廓 > 品质 > 品类（攻略口径）
CLUE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "outline": ("轮廓", "外形", "形状"),
    "quality": ("品质", "稀有", "星级"),
    "category": ("品类", "类别", "种类"),
    "exact": ("全部", "完整", "所有信息", "具体"),
    "percell": ("每格", "格均", "单格"),
}
CLUE_WEIGHT = {"exact": 100, "percell": 90, "outline": 60, "quality": 55, "category": 35}

# 线索单价 → 场次。场次名必须与 `const.ARENA_ALIASES` 的规范名一致
# （public / upstart / tycoon）；早前这里写成 "rich"/"tycoon"，与 const 的
# "tycoon"/"upstart" 撞名，`canonical_arena("rich")` 会把富豪场降级成 public。
# 阈值取自 sr420r/auction-tycoon-zzz 的场次识别：≥5500 富豪、≥1500 新贵。
ARENA_BY_CLUE_PRICE: tuple[tuple[int, str], ...] = ((5500, "tycoon"), (1500, "upstart"))


@dataclass
class Coverage:
    """一帧盘面的揭示情况。所有比例都是像素占比，跨分辨率可比。"""
    unrevealed_ratio: float = 1.0
    colored_ratio: float = 0.0
    confidence: str = "low"   # high / mid / low

    def to_dict(self) -> dict[str, Any]:
        return {
            "unrevealed_ratio": round(self.unrevealed_ratio, 4),
            "colored_ratio": round(self.colored_ratio, 4),
            "confidence": self.confidence,
        }


def board_coverage(frame: Any, roi: tuple[float, float, float, float] | None = None) -> Coverage:
    """统计盘面白块（未揭示）与有色块占比，并给出估值可信度。"""
    cov = Coverage()
    if frame is None or np is None:
        return cov
    try:
        arr = np.asarray(frame)
    except Exception:
        return cov
    if arr.ndim < 3 or arr.shape[2] < 3:
        return cov

    import cv2

    h, w = arr.shape[0], arr.shape[1]
    if roi:
        x0, y0, x1, y1 = roi
        arr = arr[int(h * y0):int(h * y1), int(w * x0):int(w * x1)]
        if arr.size == 0:
            return cov
    hsv = cv2.cvtColor(arr, cv2.COLOR_BGR2HSV)
    s = hsv[:, :, 1]
    v = hsv[:, :, 2]
    total = float(arr.shape[0] * arr.shape[1]) or 1.0
    white = (s < 40) & (v > 190)          # 未揭示白块
    colored = (s >= 90) & (v >= 110)      # 已揭示（有品质色）
    cov.unrevealed_ratio = float(white.sum()) / total
    cov.colored_ratio = float(colored.sum()) / total
    cov.confidence = confidence_of(cov.unrevealed_ratio)
    return cov


def confidence_of(unrevealed_ratio: float) -> str:
    """按未揭示比例给可信度。阈值来自攻略的「块数」口径，按 120 格换算成比例。"""
    blocks = max(0.0, min(1.0, unrevealed_ratio)) * 120.0
    if blocks <= 2:
        return "high"
    if blocks <= 8:
        return "mid"
    return "low"


def score_clue(text: str) -> int:
    """线索文本 → 信息价值分。命中越多/越高阶，分越高；认不出就是 0（不猜）。"""
    if not text:
        return 0
    best = 0
    for kind, words in CLUE_KEYWORDS.items():
        if any(word in text for word in words):
            best = max(best, CLUE_WEIGHT[kind])
    return best


def rank_clues(cards: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """把候选卡按信息价值排序，价格作为次级键（同分买便宜的）。

    每张卡：{"text": 文本, "price": 价格}；返回按 score 降序、再按 price 升序的副本。
    """
    scored: list[dict[str, Any]] = []
    for card in cards:
        text = str(card.get("text") or "")
        price = int(card.get("price") or 0)
        scored.append({**card, "score": score_clue(text), "price": price})
    scored.sort(key=lambda c: (-int(c["score"]), int(c["price"])))
    return scored


def pick_clue(cards: Iterable[dict[str, Any]], max_price: int) -> dict[str, Any] | None:
    """选一条：先按价值排序，再取第一条价格可承受的。全都超预算则返回 None。"""
    for card in rank_clues(cards):
        if int(card["score"]) <= 0:
            continue
        if max_price and int(card["price"]) > max_price:
            continue
        return card
    return None


def infer_arena(clue_price: int) -> str | None:
    """用线索单价反推场次。价格不可读（<=0）时返回 None，绝不默认。"""
    price = int(clue_price or 0)
    if price <= 0:
        return None
    for threshold, arena in ARENA_BY_CLUE_PRICE:
        if price >= threshold:
            return arena
    return "public"
