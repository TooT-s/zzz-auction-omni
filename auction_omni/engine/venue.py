"""Venue recognition from objective on-screen signals.

Signals (from sr420r/auction-tycoon-zzz + LS-plan bridge contract):
  * lobby text: 富豪场 / 新贵场 / 大众场
  * clue shop unit prices (purchase phase only): >= 5500 -> fuhao; 1500..4500 -> xingui
  * quick-bid step: 2,000,000 / 1,000,000 / 200,000
  * bid step: 500,000 / 250,000 / 20,000
  * entry fee: 100,000 / 50,000 / 0
Conflicting or insufficient evidence returns venue=None so the caller can pause.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Optional

from .models import normalize_venue


@dataclass
class VenueGuess:
    venue: Optional[str]
    confidence: float
    source: str
    reasons: list[str] = field(default_factory=list)
    conflict: bool = False
    scores: dict[str, float] = field(default_factory=dict)

    def to_public(self) -> dict:
        return {
            "venue": self.venue, "confidence": round(self.confidence, 3), "source": self.source,
            "reasons": list(self.reasons), "conflict": self.conflict,
            "scores": {k: round(v, 2) for k, v in self.scores.items()},
        }


def _add(scores: dict[str, float], key: str, value: float, reason: str, reasons: list[str]) -> None:
    scores[key] = scores.get(key, 0.0) + value
    reasons.append(reason)


def recognize_venue(
    texts: Iterable[str] = (),
    clue_shop_prices: Iterable[int] = (),
    bid_steps: Iterable[int] = (),
    quick_steps: Iterable[int] = (),
    entry_fees: Iterable[int] = (),
    configured: Optional[str] = None,
) -> VenueGuess:
    scores = {"dazhong": 0.0, "xingui": 0.0, "fuhao": 0.0}
    reasons: list[str] = []

    for t in texts or ():
        s = str(t)
        if "富豪场" in s:
            _add(scores, "fuhao", 3.0, "文本：富豪场", reasons)
        elif "新贵场" in s:
            _add(scores, "xingui", 3.0, "文本：新贵场", reasons)
        elif "大众场" in s:
            _add(scores, "dazhong", 3.0, "文本：大众场", reasons)

    prices = [int(p) for p in (clue_shop_prices or ()) if p is not None and int(p) > 0]
    if prices:
        if all(1500 <= p <= 4500 for p in prices):
            _add(scores, "xingui", 2.0, f"线索商店单价 {min(prices)}~{max(prices)} ∈ 新贵场区间", reasons)
        elif all(p >= 5500 for p in prices):
            _add(scores, "fuhao", 2.0, f"线索商店单价 ≥5500（{min(prices)}~{max(prices)}）", reasons)

    for step in bid_steps or ():
        step = int(step)
        if step == 500_000:
            _add(scores, "fuhao", 1.5, "加价步长 500,000", reasons)
        elif step == 250_000:
            _add(scores, "xingui", 1.5, "加价步长 250,000", reasons)
        elif step == 20_000:
            _add(scores, "dazhong", 1.5, "加价步长 20,000", reasons)

    for step in quick_steps or ():
        step = int(step)
        if step == 2_000_000:
            _add(scores, "fuhao", 2.0, "快捷加价 2,000,000", reasons)
        elif step == 1_000_000:
            _add(scores, "xingui", 2.0, "快捷加价 1,000,000", reasons)
        elif step == 200_000:
            _add(scores, "dazhong", 2.0, "快捷加价 200,000", reasons)

    for fee in entry_fees or ():
        fee = int(fee)
        if fee == 100_000:
            _add(scores, "fuhao", 1.0, "入场费 100,000", reasons)
        elif fee == 50_000:
            _add(scores, "xingui", 1.0, "入场费 50,000", reasons)
        elif fee == 0:
            _add(scores, "dazhong", 1.0, "入场费 0", reasons)

    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    best_key, best = ranked[0]
    second = ranked[1][1]
    if best >= 2.0 and best > second:
        return VenueGuess(best_key, min(1.0, best / 6.0), "signals", reasons, conflict=False, scores=scores)

    cfg = normalize_venue(configured)
    if best > 0 and best == second:
        return VenueGuess(None, 0.0, "conflict", reasons, conflict=True, scores=scores)
    if best >= 1.0 and best > second and cfg is None:
        # weak but unique evidence: still allow with low confidence
        return VenueGuess(best_key, min(0.4, best / 6.0), "signals_weak", reasons, conflict=False, scores=scores)
    if cfg is not None:
        return VenueGuess(cfg, 0.3, "config_fallback", reasons + ["信号不足，回退到配置场次（低置信）"], conflict=False, scores=scores)
    return VenueGuess(None, 0.0, "unknown", reasons, conflict=False, scores=scores)
