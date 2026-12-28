"""藏品估值：从图鉴候选里算"这一盘值多少钱"的数学上下界。

为什么要上下界而不是一个数：OCR 只能看到"几格、什么类别、什么品质"，
真实成交价取决于具体是哪几件藏品。给出一个数会把"不知道"伪装成"知道"；
给出 ``[lo, hi]`` 才能让决策说出"最坏也不亏"或"最好也亏"。

算法是 0/1 背包 DP：``dp[c] = (最小总值, 最大总值)``，物品各用一次，
容量等于已揭示格数。它精确（不打折扣、不采样），代价是 O(物品数 × 格数)。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

CATALOG_PATH = Path(__file__).parent / "assets" / "auction-catalog.json"


@dataclass(frozen=True)
class Item:
    item_id: int
    name: str
    category: str
    quality: str
    width: int
    height: int
    value: int

    @property
    def cells(self) -> int:
        return max(1, self.width * self.height)


@dataclass(frozen=True)
class Bounds:
    """估值的上下界。``exact=False`` 表示容量凑不出精确解，只能用均值兜底。"""
    cells: int
    lo: int
    hi: int
    mean: int
    pool: int
    exact: bool

    @property
    def mid(self) -> int:
        return (self.lo + self.hi) // 2

    def as_payload(self) -> dict[str, Any]:
        return {
            "cells": self.cells, "lo": self.lo, "hi": self.hi,
            "mid": self.mid, "mean": self.mean, "pool": self.pool, "exact": self.exact,
        }


@lru_cache(maxsize=4)
def load_items(path: Optional[str] = None) -> tuple[Item, ...]:
    source = Path(path) if path else CATALOG_PATH
    if not source.exists():
        return ()
    raw = json.loads(source.read_text(encoding="utf-8"))
    rows = raw.get("items") if isinstance(raw, dict) else raw
    items: list[Item] = []
    for row in rows or []:
        try:
            items.append(Item(
                item_id=int(row["id"]),
                name=str(row.get("name") or ""),
                category=str(row.get("category") or ""),
                quality=str(row.get("quality") or ""),
                width=int(row.get("width") or 1),
                height=int(row.get("height") or 1),
                value=int(row.get("value") or 0),
            ))
        except (KeyError, TypeError, ValueError):
            continue
    return tuple(items)


def filter_items(
    items: Sequence[Item],
    *,
    categories: Iterable[str] | None = None,
    exclude_categories: Iterable[str] | None = None,
    qualities: Iterable[str] | None = None,
    max_value: int | None = None,
    max_cells: int | None = None,
) -> tuple[Item, ...]:
    keep_cat = set(categories or ())
    drop_cat = set(exclude_categories or ())
    keep_q = set(qualities or ())
    out = []
    for item in items:
        if keep_cat and item.category not in keep_cat:
            continue
        if drop_cat and item.category in drop_cat:
            continue
        if keep_q and item.quality not in keep_q:
            continue
        if max_value is not None and item.value > max_value:
            continue
        if max_cells is not None and item.cells > max_cells:
            continue
        out.append(item)
    return tuple(out)


def subset_bounds(items: Sequence[Item], cells: int) -> Optional[Bounds]:
    """容量恰好 ``cells`` 时的价值上下界（0/1 背包，物品各用一次）。"""
    if cells <= 0 or not items:
        return None
    inf = float("inf")
    lo_dp: list[float] = [inf] * (cells + 1)
    hi_dp: list[float] = [-inf] * (cells + 1)
    lo_dp[0] = 0
    hi_dp[0] = 0
    for item in items:
        cost, value = item.cells, item.value
        if cost > cells:
            continue
        for cap in range(cells, cost - 1, -1):
            if lo_dp[cap - cost] is not inf:
                cand = lo_dp[cap - cost] + value
                if cand < lo_dp[cap]:
                    lo_dp[cap] = cand
            if hi_dp[cap - cost] != -inf:
                cand_hi = hi_dp[cap - cost] + value
                if cand_hi > hi_dp[cap]:
                    hi_dp[cap] = cand_hi
    total_cells = sum(item.cells for item in items)
    per_cell = sum(item.value for item in items) / total_cells if total_cells else 0.0
    mean = int(per_cell * cells)
    if lo_dp[cells] is inf or hi_dp[cells] == -inf:
        # 凑不出精确容量（比如只剩 2×2 的藏品却有 3 格要填）：退回均值并标注不精确
        return Bounds(cells=cells, lo=mean, hi=mean, mean=mean,
                      pool=len(items), exact=False)
    return Bounds(cells=cells, lo=int(lo_dp[cells]), hi=int(hi_dp[cells]),
                  mean=mean, pool=len(items), exact=True)


def estimate(
    cells: int,
    *,
    items: Sequence[Item] | None = None,
    categories: Iterable[str] | None = None,
    exclude_categories: Iterable[str] | None = None,
    qualities: Iterable[str] | None = None,
    max_value: int | None = None,
) -> Optional[Bounds]:
    """带类别/品质筛选的估值入口；筛完没有候选就返回 None（不编数）。"""
    pool = items if items is not None else load_items()
    pool = filter_items(pool, categories=categories, exclude_categories=exclude_categories,
                        qualities=qualities, max_value=max_value, max_cells=cells)
    if not pool:
        return None
    return subset_bounds(pool, cells)


def verdict(bounds: Bounds | None, cost: int, margin: int = 0) -> str:
    """把上下界翻成一句能直接据以决策的话。"""
    if bounds is None:
        return "unknown"
    if bounds.hi - margin < cost:
        return "loss_even_best"      # 最好也亏 → 不该出价
    if bounds.lo - margin >= cost:
        return "profit_even_worst"   # 最坏也赚 → 可以更激进
    return "depends"                 # 区间跨过成本线 → 看风险偏好
