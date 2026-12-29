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
    "total_value": ("整箱总价值", "总价值", "整箱价值"),
    "total_count": ("总数量", "件数"),
    "max_value": ("最高价值", "最高价"),
    "avg_price": ("均价", "平均价值"),
    "cells": ("占格", "格数"),
    "outline": ("轮廓", "外形", "形状"),
    "quality": ("品质", "稀有", "星级"),
    "category": ("品类", "类别", "种类"),
    "exact": ("全部", "完整", "所有信息", "具体"),
    "percell": ("每格", "格均", "单格"),
}
CLUE_WEIGHT = {"total_value": 100, "exact": 100, "total_count": 95, "percell": 90,
               "max_value": 80, "avg_price": 70, "cells": 65, "outline": 60,
               "quality": 55, "category": 35}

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
        # 打分看描述行（"desc"）；按钮行（"text"）只有「竞价/购买」，用它打分会恒为 0
        text = str(card.get("desc") or card.get("text") or "")
        price = int(card.get("price") or 0)
        scored.append({**card, "score": score_clue(text), "price": price})
    scored.sort(key=lambda c: (-int(c["score"]), int(c["price"])))
    return scored


INFO_REALIZE_RATIO = 0.65
"""信息价值的变现比例。

上游（LLsetnow/ZenlessZoneZero-Auction-Advisor 的决策层）把"线索值多少分"折算成钱时
只按 65% 计：线索让你更准，但准出来的钱要再跟对手分、还要在未知格上摊薄，
所以**不能**把信息价值当等额现金去付。我们此前只设了硬价上限（``clue_max_price``），
等于假设"分数×单价"能全额变现——这是第一个漏。
"""

SAME_KIND_FACTOR = 0.05
"""同 kind 线索的覆盖折减。

同一局里再买一张同 kind 的线索（例如已经知道"所有藏品的总价值"又买"整箱总价值"），
对决策的信息增量几乎为零；上游给 5% 而不是 0，是因为粒度不同（品类/品质/格数）
时仍可能带来一点区分度。我们此前完全不看 kind，是第二个漏。
"""


KIND_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("total_value", ("整箱总价值", "总价值", "整箱价值")),
    ("total_count", ("总数量", "数量为", "件数")),
    ("avg_price", ("均价", "平均价值")),
    ("max_value", ("最高价值", "最高价")),
    ("cells", ("占格", "格数")),
)


def clue_kind(text: str) -> str | None:
    """取线索的 kind。先按上游的 kind 词表（价值/数量/均价/最高/格数），再退到信息粒度表。"""
    s = str(text or "")
    for kind, words in KIND_PATTERNS:
        if any(word in s for word in words):
            return kind
    best: tuple[int, str] | None = None
    for kind, words in CLUE_KEYWORDS.items():
        for word in words:
            if word and word in s:
                weight = int(CLUE_WEIGHT.get(kind, 0))
                if best is None or weight > best[0]:
                    best = (weight, kind)
    return best[1] if best else None


def clue_value_cap(score: int, price_per_score: int, *, same_kind: bool = False) -> int:
    """一张线索最多值多少钱：score × 单价 × 0.65（同 kind 再 × 0.05）。"""
    eff = float(max(0, int(score)))
    if same_kind:
        eff *= SAME_KIND_FACTOR
    return int(eff * max(1, int(price_per_score)) * INFO_REALIZE_RATIO)


def pick_clue(
    cards: Iterable[dict[str, Any]],
    max_price: int,
    *,
    price_per_score: int = 0,
    bought_kinds: Iterable[str] = (),
) -> dict[str, Any] | None:
    """选一条：先按价值排序，再取第一条价格可承受的。全都超预算则返回 None。

    ``price_per_score`` > 0 时额外套用"信息价值上限"（0.65 变现比例 + 同 kind 0.05），
    这是上游决策层的三道漏里我们能落地的那两个；不传则退化为旧的纯硬上限口径。
    """
    taken = {str(k) for k in bought_kinds if k}
    for card in rank_clues(cards):
        score = int(card["score"])
        if score <= 0:
            continue
        price = int(card["price"])
        if max_price and price > max_price:
            continue
        if price_per_score > 0:
            kind = clue_kind(card.get("desc") or card.get("text", ""))
            cap = clue_value_cap(score, price_per_score, same_kind=bool(kind and kind in taken))
            if price > cap:
                continue
            card = dict(card, value_cap=cap, kind=kind)
        return card
    return None


def plan_clue_action(
    cards: Iterable[dict[str, Any]],
    entry_point: Any,
    *,
    round_num: int,
    panel_round: int,
    max_price: int,
    price_per_score: int = 0,
    bought_kinds: Iterable[str] = (),
) -> tuple[str, Any]:
    """本帧该对线索做什么：``("buy", card)`` / ``("open", point)`` / ``("none", None)``。

    真机证据（15:22 那局）：``clue_none`` 62 次、``clue_buy`` 2 次 —— 三张卡在
    「线索购买」面板里，不先点开入口，OCR 只看得到入口按钮和"本轮已购0/1"。
    这里把「该不该先点入口」定成纯逻辑，app 只负责把 ``entry_point`` 传进来，
    这样不导入 Qt/pynput 也能被测试覆盖。
    """
    available = [c for c in cards if c.get("state") == "available"]
    card = pick_clue(
        available,
        max_price,
        price_per_score=price_per_score,
        bought_kinds=bought_kinds,
    )
    if card is not None:
        return ("buy", card)
    if entry_point is not None and panel_round != round_num:
        return ("open", entry_point)
    return ("none", None)


def infer_arena(clue_price: int) -> str | None:
    """用线索单价反推场次。价格不可读（<=0）时返回 None，绝不默认。"""
    price = int(clue_price or 0)
    if price <= 0:
        return None
    for threshold, arena in ARENA_BY_CLUE_PRICE:
        if price >= threshold:
            return arena
    return "public"
