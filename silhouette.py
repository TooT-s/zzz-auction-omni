"""藏品轮廓颜色 → 品类线索（用户真机观察：不同颜色轮廓代表不同价值，且不是所有轮廓都带颜色）。

诚实边界：
- 「颜色→具体价值」没有标定数据，这里**只做计数与相对分层**，不换算成钱。
- 输出的用途是给估值一个**方向性证据**（偏贵/偏便宜/中性），以及判断「本局有值得拍的货」，
  绝不单独决定出价金额。金额仍由 bidding.plan_bid 的护栏链决定。

用法：
    summary = analyze(frame)          # frame: BGR ndarray
    if summary.tier is ValueTier.HIGH: ...
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

try:  # 允许在没有 numpy/cv2 的环境里 import 本模块做静态检查
    import numpy as np  # type: ignore
except Exception:  # pragma: no cover
    np = None  # type: ignore


class ValueTier(str, Enum):
    HIGH = "high"      # 金/橙/红：贵
    MID = "mid"        # 紫/蓝：中
    LOW = "low"        # 绿/白：便宜
    UNKNOWN = "unknown"


# HSV 色相区间（OpenCV 的 H 是 0~179）。同一档内部按面积投票。
TIER_HUES: dict[str, list[tuple[int, int]]] = {
    "high": [(0, 12), (160, 179), (13, 22)],   # 红 / 品红 / 橙
    "mid": [(120, 159), (100, 119)],           # 蓝 / 紫
    "low": [(23, 45), (46, 99)],               # 黄(偏绿) / 绿-青
}

MIN_AREA_RATIO = 0.0004   # 单个色块占画面面积下限，滤掉图标噪点
MIN_SAT = 90              # 低饱和度当灰色，不算有色轮廓
MIN_VAL = 110             # 太暗的不算（阴影/背景）


@dataclass
class SilhouetteSummary:
    """一帧的轮廓颜色统计。数值都是「占画面比例」，可跨分辨率比较。"""
    counts: dict[str, int] = field(default_factory=dict)
    area_ratio: dict[str, float] = field(default_factory=dict)
    tier: ValueTier = ValueTier.UNKNOWN
    total_blobs: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "counts": dict(self.counts),
            "area_ratio": {k: round(v, 6) for k, v in self.area_ratio.items()},
            "tier": self.tier.value,
            "total_blobs": self.total_blobs,
        }


def _bucket_of(hue: int) -> str | None:
    for bucket, ranges in TIER_HUES.items():
        for lo, hi in ranges:
            if lo <= hue <= hi:
                return bucket
    return None


def analyze(frame: Any) -> SilhouetteSummary:
    """统计画面里带色轮廓的分布。frame 为 None 或非图像时返回空结果，绝不抛异常。"""
    summary = SilhouetteSummary()
    if frame is None or np is None:
        return summary
    try:
        arr = np.asarray(frame)
    except Exception:
        return summary
    if arr.ndim < 3 or arr.shape[2] < 3:
        return summary

    import cv2  # 只在真要分析时导入

    h = arr.shape[0]
    w = arr.shape[1]
    total = float(h * w) or 1.0
    hsv = cv2.cvtColor(arr, cv2.COLOR_BGR2HSV) if arr.shape[2] == 3 else arr
    sat = hsv[:, :, 1]
    val = hsv[:, :, 2]
    hue = hsv[:, :, 0]
    mask = (sat >= MIN_SAT) & (val >= MIN_VAL)
    if not mask.any():
        return summary

    per_bucket_area = {k: 0.0 for k in TIER_HUES}
    per_bucket_count = {k: 0 for k in TIER_HUES}
    for bucket, ranges in TIER_HUES.items():
        m = np.zeros((h, w), dtype=bool)
        for lo, hi in ranges:
            m |= mask & (hue >= lo) & (hue <= hi)
        area = float(m.sum())
        if area <= 0:
            continue
        min_area = MIN_AREA_RATIO * total
        if area < min_area:
            continue
        # 连通域个数：粗略用面积/典型块大小估，避免 cv2.findContours 每帧开销
        approx = max(1, int(area / (min_area * 6)))
        per_bucket_area[bucket] += area / total
        per_bucket_count[bucket] += approx

    summary.counts = {k: v for k, v in per_bucket_count.items() if v}
    summary.area_ratio = {k: v for k, v in per_bucket_area.items() if v}
    summary.total_blobs = sum(summary.counts.values())
    if not summary.total_blobs:
        return summary

    ranked = sorted(summary.area_ratio.items(), key=lambda kv: kv[1], reverse=True)
    top_bucket, top_share = ranked[0]
    summary.tier = (
        ValueTier(top_bucket) if top_share >= 0.5 else ValueTier.UNKNOWN
    )
    return summary


def tier_hint(tier: ValueTier) -> dict[str, Any]:
    """给估值层的方向性建议。只调置信度与「是否值得拍」，不改金额。"""
    if tier is ValueTier.HIGH:
        return {"raise_confidence": True, "worth_bidding": True, "bias": 1.10}
    if tier is ValueTier.MID:
        return {"raise_confidence": True, "worth_bidding": True, "bias": 1.00}
    if tier is ValueTier.LOW:
        return {"raise_confidence": False, "worth_bidding": True, "bias": 0.92}
    return {"raise_confidence": False, "worth_bidding": True, "bias": 1.00}
