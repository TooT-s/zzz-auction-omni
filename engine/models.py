"""Domain models for the integrated ZZZ auction assistant.

All money values are integer coins unless explicitly stated.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Optional

import numpy as np

QUALITIES: tuple[str, ...] = ("C", "B", "A", "S", "Z")
CATEGORIES: tuple[str, ...] = (
    "战术装备",
    "工业物资",
    "珠宝饰品",
    "音像文件",
    "收藏纪念",
    "日用服饰",
)
BOARD_ROWS = 10
BOARD_COLS = 12
BOARD_CELLS = BOARD_ROWS * BOARD_COLS
# Effective fillable cells in the 12x10 board (about 15 margin cells stay empty;
# LH0310 uses 105 as the expected fill, average occupancy 103.7/120).
EFFECTIVE_BOARD_CELLS = 105


# --------------------------------------------------------------------------
# Venue rules (one source of truth, aligned with OneDragon bridge contract)
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class VenueRules:
    key: str
    name: str
    entry_fee: int
    opening_bid: int
    bid_step: int
    quick_step: int
    max_bid: int = 9_000_000

    def is_legal_bid(self, price: int) -> bool:
        if price is None or price <= 0:
            return False
        return (
            self.opening_bid <= price <= self.max_bid
            and (price - self.opening_bid) % self.bid_step == 0
        )

    def legal_floor(self, amount: int) -> int:
        """Largest legal bid <= amount, or 0 when below the opening bid."""
        if amount is None or amount < self.opening_bid:
            return 0
        k = (min(int(amount), self.max_bid) - self.opening_bid) // self.bid_step
        return self.opening_bid + k * self.bid_step

    def legal_ceil(self, amount: int) -> int:
        if amount is None or amount <= self.opening_bid:
            return self.opening_bid
        k = -(-(int(amount) - self.opening_bid) // self.bid_step)
        price = self.opening_bid + k * self.bid_step
        return price if price <= self.max_bid else 0

    def next_legal_bid(self, current_highest: Optional[int]) -> Optional[int]:
        """The next bid a player must place. None when above the cap."""
        if current_highest is None or current_highest <= 0:
            return self.opening_bid
        nxt = current_highest + self.bid_step
        return nxt if nxt <= self.max_bid else None

    def legal_bids(self, low: int, high: int) -> list[int]:
        low = max(int(low), self.opening_bid)
        k0 = -(-(low - self.opening_bid) // self.bid_step)
        first = self.opening_bid + k0 * self.bid_step
        return [p for p in range(first, min(int(high), self.max_bid) + 1, self.bid_step)]


VENUES: dict[str, VenueRules] = {
    "dazhong": VenueRules("dazhong", "大众场", 0, 30_000, 20_000, 200_000, 3_000_000),
    "xingui": VenueRules("xingui", "新贵场", 50_000, 250_000, 250_000, 1_000_000, 9_000_000),
    "fuhao": VenueRules("fuhao", "富豪场", 100_000, 600_000, 500_000, 2_000_000, 9_000_000),
}
VENUE_ALIASES: dict[str, str] = {
    "dazhong": "dazhong", "public": "dazhong", "大众场": "dazhong", "大众": "dazhong",
    "xingui": "xingui", "upstart": "xingui", "新贵场": "xingui", "新贵": "xingui",
    "fuhao": "fuhao", "tycoon": "fuhao", "富豪场": "fuhao", "富豪": "fuhao",
}


def normalize_venue(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    return VENUE_ALIASES.get(str(value).strip().lower()) or VENUE_ALIASES.get(str(value).strip())


# --------------------------------------------------------------------------
# Catalog / board / clues
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class CatalogItem:
    id: int
    name: str
    category: str
    quality: str
    price: int
    w: int
    h: int

    @property
    def cells(self) -> int:
        return self.w * self.h

    @property
    def shape(self) -> tuple[int, int]:
        return (max(self.w, self.h), min(self.w, self.h))


@dataclass
class BoardItem:
    """A revealed piece on the 12x10 board.

    r/c are the top-left cell (0-based). h/w are the footprint of the item.
    ``outline`` False means only one known cell (dashed reveal, size unknown).
    """

    r: int
    c: int
    h: int = 1
    w: int = 1
    quality: Optional[str] = None
    category: Optional[str] = None
    exact_id: Optional[int] = None
    outline: bool = True

    @property
    def cells(self) -> int:
        if not self.outline:
            return 1
        return max(1, self.h) * max(1, self.w)

    @property
    def shape(self) -> tuple[int, int]:
        return (max(self.h, self.w), min(self.h, self.w))

    def to_public(self) -> dict[str, Any]:
        return {
            "r": self.r, "c": self.c, "h": self.h, "w": self.w,
            "quality": self.quality, "category": self.category,
            "exact_id": self.exact_id, "outline": self.outline,
        }


@dataclass
class Clue:
    """A parsed numeric clue.

    ``kind`` examples: total_value, total_count, quality_value, quality_count,
    quality_cells, quality_avg, category_value, category_count, cell_count,
    max_quality, max_value, quality_max_value, quality_category_count, unknown.
    """

    text: str
    kind: str = "unknown"
    quality: Optional[str] = None
    category: Optional[str] = None
    metric: Optional[str] = None  # count | value | cells | avg | max_quality | max_value
    value: Optional[int] = None
    cells: Optional[int] = None
    scope: str = "unknown"  # total | quality | category | quality_category | cell | category_quality
    source: str = "private"  # public | private | auction

    def to_public(self) -> dict[str, Any]:
        return {
            "text": self.text, "kind": self.kind, "quality": self.quality,
            "category": self.category, "metric": self.metric, "value": self.value,
            "cells": self.cells, "scope": self.scope, "source": self.source,
        }


@dataclass
class ClueCard:
    slot: int
    text: str
    price: Optional[int] = None      # private-purchase price
    next_bid: Optional[int] = None   # next legal bid in auction
    leading: bool = False
    clue: Optional[Clue] = None

    def resolved_clue(self) -> Clue:
        if self.clue is None:
            from .clues import parse_clue  # local import to avoid cycle
            self.clue = parse_clue(self.text)
        return self.clue


# --------------------------------------------------------------------------
# Posterior & decisions
# --------------------------------------------------------------------------
@dataclass
class Posterior:
    mean: float
    std: float
    quantiles: dict[str, float]
    bins: list[dict[str, Any]]
    below_start: float
    sims: int
    valid_sims: int
    valid_rate: float
    confidence: str  # high | medium | low
    low_bound: int
    high_bound: int
    revealed_value: float
    revealed_cells: int
    unknown_count: float
    notes: list[str] = field(default_factory=list)
    benchmark_lines: dict[str, int] = field(default_factory=dict)
    values: Optional[np.ndarray] = field(default=None, repr=False)

    def quantile(self, p: float) -> float:
        name = f"P{int(round(p * 100))}"
        if name in self.quantiles:
            return float(self.quantiles[name])
        if self.values is not None and len(self.values):
            return float(np.quantile(self.values, p))
        return float(self.mean)

    def break_even_prob(self, price: int, spent: int = 0, entry: int = 0, min_profit: int = 0) -> float:
        """P(box_value >= price + spent + entry + min_profit)."""
        if self.values is None or len(self.values) == 0:
            return 0.0
        threshold = price + spent + entry + min_profit
        return float(np.mean(self.values >= threshold))

    def expected_net(self, price: int, spent: int = 0, entry: int = 0) -> float:
        return float(self.mean) - price - spent - entry

    def probability_above(self, threshold: float) -> float:
        if self.values is None or len(self.values) == 0:
            return 0.0
        return float(np.mean(self.values >= threshold))

    def to_public(self) -> dict[str, Any]:
        return {
            "mean": round(self.mean, 1),
            "std": round(self.std, 1),
            "quantiles": {k: round(v, 1) for k, v in self.quantiles.items()},
            "bins": self.bins,
            "below_start": round(self.below_start, 4),
            "sims": self.sims,
            "valid_sims": self.valid_sims,
            "valid_rate": round(self.valid_rate, 4),
            "confidence": self.confidence,
            "low_bound": int(self.low_bound),
            "high_bound": int(self.high_bound),
            "revealed_value": round(self.revealed_value, 1),
            "revealed_cells": self.revealed_cells,
            "unknown_count": self.unknown_count,
            "notes": self.notes,
            "benchmark_lines": self.benchmark_lines,
        }


@dataclass
class FinalTicket:
    """Single execution contract for the final auction.

    Semantics (from the LS-plan bridge contract):
      * walk_away_bid is the authoritative ceiling for the **bid price**.
      * next_legal_bid <= target_bid <= min(effective_walk_away_bid, user_hard_cap)
      * recommended_cap is display-only and must never be used to clamp.
      * tri-state: >0 can bid, 0 explicit stop, None unavailable.
    """

    phase: str = "FINAL_BID"
    arena: str = "xingui"
    risk_profile: str = "balanced"
    action: str = "hold"  # bid | hold | stop
    current_highest: Optional[int] = None
    next_legal_bid: Optional[int] = None
    walk_away_bid: Optional[int] = None
    effective_walk_away_bid: Optional[int] = None
    recommended_cap: Optional[int] = None
    target_bid: Optional[int] = None
    user_hard_cap: int = 0
    win_prob: Optional[float] = None
    ev: Optional[float] = None
    reason: str = ""
    mode: str = "smart"
    ready: bool = True
    busy: bool = False
    stale: bool = False
    provisional: bool = False
    committed: bool = True
    confidence: str = "high"

    def to_public(self) -> dict[str, Any]:
        return {
            "phase": self.phase, "arena": self.arena, "risk_profile": self.risk_profile,
            "action": self.action, "current_highest": self.current_highest,
            "next_legal_bid": self.next_legal_bid, "walk_away_bid": self.walk_away_bid,
            "effective_walk_away_bid": self.effective_walk_away_bid,
            "recommended_cap": self.recommended_cap, "target_bid": self.target_bid,
            "user_hard_cap": self.user_hard_cap,
            "win_prob": None if self.win_prob is None else round(self.win_prob, 4),
            "ev": None if self.ev is None else round(self.ev, 1),
            "reason": self.reason, "mode": self.mode, "ready": self.ready,
            "busy": self.busy, "stale": self.stale, "provisional": self.provisional,
            "committed": self.committed, "confidence": self.confidence,
        }


@dataclass
class ClueDecision:
    action: str  # buy | bid | skip | pass | wait
    slot: Optional[int] = None
    price: Optional[int] = None
    cap: Optional[int] = None
    score: float = 0.0
    eff_score: float = 0.0
    utility: float = 0.0
    reason: str = ""

    def to_public(self) -> dict[str, Any]:
        return {
            "action": self.action, "slot": self.slot, "price": self.price, "cap": self.cap,
            "score": round(self.score, 2), "eff_score": round(self.eff_score, 2),
            "utility": round(self.utility, 3), "reason": self.reason,
        }


@dataclass
class MatchRecord:
    match_id: str
    venue: str
    strategy: str
    risk: str
    agent: str = "general"
    won: bool = False
    entry_fee: int = 0
    clue_spend: int = 0
    final_bid: int = 0
    box_value: int = 0
    dividend: int = 0
    net: int = 0
    duration: float = 0.0
    predicted_mean: Optional[float] = None
    predicted_p10: Optional[float] = None
    predicted_p50: Optional[float] = None
    predicted_p90: Optional[float] = None
    predicted_low: Optional[int] = None
    predicted_high: Optional[int] = None
    confidence: Optional[str] = None
    clues_confirmed: int = 0
    revealed_cells: int = 0
    faults: int = 0
    notes: str = ""
    # 回合结束时刻（epoch 秒）。用于「单位时间收益」——只看 net 总量无法比较
    # 不同挂机时长的效率，所以时间戳是这套账目的必需字段，而不是装饰。
    ts: float = field(default_factory=time.time)

    def to_public(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items()}
