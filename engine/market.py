"""Market monitor: clue price index, final-auction premium, rival profile.

Everything here is derived from our own observed decisions/settlements and is
fed back into the decision layer as a *competition pressure* in [0, 1].
No fabricated market data: empty history => pressure 0, state "unknown".
"""
from __future__ import annotations

import json
import statistics
from collections import defaultdict, deque
from pathlib import Path
from typing import Any, Optional


def _median(xs: list[float]) -> Optional[float]:
    return float(statistics.median(xs)) if xs else None


def _p75(xs: list[float]) -> Optional[float]:
    if not xs:
        return None
    s = sorted(xs)
    idx = min(len(s) - 1, int(round(0.75 * (len(s) - 1))))
    return float(s[idx])


class MarketMonitor:
    def __init__(self, max_events: int = 5000) -> None:
        self.max_events = max_events
        self.clue_events: deque[dict[str, Any]] = deque(maxlen=max_events)
        self.final_events: deque[dict[str, Any]] = deque(maxlen=max_events)
        self.settlement_events: deque[dict[str, Any]] = deque(maxlen=max_events)

    # ------------------------------------------------------------------ ingest
    def record_clue(self, venue: str, round_num: int, kind: str, price: int,
                    source: str, score: Optional[float] = None, won: bool = True) -> None:
        self.clue_events.append({
            "venue": venue, "round": int(round_num), "kind": kind, "price": int(price),
            "source": source, "score": None if score is None else round(float(score), 2),
            "won": bool(won),
        })

    def record_auction(self, venue: str, round_num: int, kind: str, hammer_price: int,
                       score: Optional[float] = None, won: bool = True) -> None:
        self.record_clue(venue, round_num, kind, hammer_price, "auction", score, won)

    def record_final(self, venue: str, highest: int, predicted_p50: Optional[float],
                     bidders: int, bid_events: int, winner: str) -> None:
        ratio = None
        if predicted_p50 and predicted_p50 > 0:
            ratio = float(highest) / float(predicted_p50)
        self.final_events.append({
            "venue": venue, "highest": int(highest),
            "p50": None if predicted_p50 is None else float(predicted_p50),
            "premium": None if ratio is None else round(ratio, 4),
            "bidders": int(bidders), "bid_events": int(bid_events), "winner": winner,
        })

    def record_settlement(self, venue: str, box_value: int, net: int, won: bool) -> None:
        self.settlement_events.append({
            "venue": venue, "box_value": int(box_value), "net": int(net), "won": bool(won),
        })

    # ------------------------------------------------------------------ derived
    def competition_pressure(self, venue: str, window: int = 20) -> float:
        ratios = [e["premium"] for e in list(self.final_events)[-window:]
                  if e["venue"] == venue and e["premium"] is not None]
        if len(ratios) < 3:
            return 0.0
        med = statistics.median(ratios)
        p = (med - 0.80) / 0.40
        return 0.0 if p < 0 else 1.0 if p > 1 else float(p)

    def market_state(self, venue: str, window: int = 20) -> str:
        ratios = [e["premium"] for e in list(self.final_events)[-window:]
                  if e["venue"] == venue and e["premium"] is not None]
        if len(ratios) < 3:
            return "unknown"
        med = statistics.median(ratios)
        if med < 0.85:
            return "cold"
        if med > 1.05:
            return "hot"
        return "normal"

    def _venue_snapshot(self, venue: str) -> dict[str, Any]:
        clue_by_kind: dict[str, list[float]] = defaultdict(list)
        clue_by_source: dict[str, list[float]] = defaultdict(list)
        for e in self.clue_events:
            if e["venue"] != venue:
                continue
            clue_by_kind[e["kind"]].append(float(e["price"]))
            clue_by_source[e["source"]].append(float(e["price"]))

        def agg(xs: list[float]) -> dict[str, Any]:
            return {
                "n": len(xs), "median": _median(xs), "p75": _p75(xs),
                "mean": round(statistics.mean(xs), 1) if xs else None,
                "min": min(xs) if xs else None, "max": max(xs) if xs else None,
            }

        finals = [e for e in self.final_events if e["venue"] == venue]
        ratios = [e["premium"] for e in finals if e["premium"] is not None]
        winners = [e["winner"] for e in finals]
        agent_wins = sum(1 for w in winners if w == "agent")
        settles = [e for e in self.settlement_events if e["venue"] == venue]
        losses = [e for e in settles if e["net"] < 0]

        return {
            "clue_prices": {k: agg(v) for k, v in sorted(clue_by_kind.items())},
            "clue_sources": {k: agg(v) for k, v in sorted(clue_by_source.items())},
            "final": {
                "n": len(finals),
                "premium_median": _median(ratios),
                "premium_p75": _p75(ratios),
                "highest_median": _median([e["highest"] for e in finals]),
                "avg_bidders": round(statistics.mean([e["bidders"] for e in finals]), 2) if finals else None,
                "avg_bid_events": round(statistics.mean([e["bid_events"] for e in finals]), 2) if finals else None,
                "agent_win_rate": round(agent_wins / len(finals), 3) if finals else None,
            },
            "settlement": {
                "n": len(settles),
                "loss_rate": round(len(losses) / len(settles), 3) if settles else None,
                "avg_box_value": round(statistics.mean([e["box_value"] for e in settles]), 1) if settles else None,
                "avg_net": round(statistics.mean([e["net"] for e in settles]), 1) if settles else None,
            },
            "pressure": round(self.competition_pressure(venue), 3),
            "state": self.market_state(venue),
        }

    def snapshot(self) -> dict[str, Any]:
        venues = sorted({e["venue"] for e in self.clue_events}
                        | {e["venue"] for e in self.final_events}
                        | {e["venue"] for e in self.settlement_events})
        return {
            "venues": {v: self._venue_snapshot(v) for v in venues},
            "totals": {
                "clue_events": len(self.clue_events),
                "final_events": len(self.final_events),
                "settlement_events": len(self.settlement_events),
            },
        }

    # ------------------------------------------------------------------ persistence
    def to_dict(self) -> dict[str, Any]:
        return {
            "clue_events": list(self.clue_events),
            "final_events": list(self.final_events),
            "settlement_events": list(self.settlement_events),
        }

    def save(self, path: Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> "MarketMonitor":
        obj = cls()
        p = Path(path)
        if not p.exists():
            return obj
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            for k, attr in (("clue_events", "clue_events"), ("final_events", "final_events"),
                            ("settlement_events", "settlement_events")):
                for e in data.get(k, []):
                    getattr(obj, attr).append(e)
        except Exception:
            pass
        return obj
