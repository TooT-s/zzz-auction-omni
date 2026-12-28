"""Ledger: match records, PnL, drawdown, profit factor and reconciliation."""
from __future__ import annotations

import json
import statistics
from pathlib import Path
from typing import Any, Optional

from .models import MatchRecord, VENUES


def compute_dividend(actual_value: int, winner_cost: int) -> int:
    """Exact loser 25% dividend formula: D = max(0, winning_bid - box_value) // 4."""
    if winner_cost <= 0 or actual_value <= 0:
        return 0
    return max(0, int(winner_cost) - int(actual_value)) // 4


class Ledger:
    def __init__(self) -> None:
        self.records: list[MatchRecord] = []

    def add(self, rec: MatchRecord) -> None:
        self.records.append(rec)

    @property
    def total_net(self) -> int:
        return sum(r.net for r in self.records)

    @property
    def matches_count(self) -> int:
        return len(self.records)

    def cumulative_series(self) -> list[int]:
        out, acc = [], 0
        for r in self.records:
            acc += r.net
            out.append(acc)
        return out

    def max_drawdown(self) -> int:
        peak, dd = 0, 0
        for v in self.cumulative_series():
            peak = max(peak, v)
            dd = min(dd, v - peak)
        return dd  # <= 0

    def summary(self) -> dict[str, Any]:
        recs = self.records
        wins = [r for r in recs if r.won]
        losses = [r for r in recs if not r.won]
        gross_profit = sum(r.net for r in recs if r.net > 0)
        gross_loss = -sum(r.net for r in recs if r.net < 0)
        nets = [r.net for r in recs]
        by_venue: dict[str, dict[str, Any]] = {}
        for v in {r.venue for r in recs}:
            vrecs = [r for r in recs if r.venue == v]
            by_venue[v] = {
                "matches": len(vrecs),
                "win_rate": round(sum(1 for r in vrecs if r.won) / len(vrecs), 3),
                "total_net": sum(r.net for r in vrecs),
                "avg_net": round(sum(r.net for r in vrecs) / len(vrecs), 1),
                "avg_duration": round(statistics.mean([r.duration for r in vrecs]), 1),
            }
        return {
            "matches": len(recs),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": round(len(wins) / len(recs), 3) if recs else 0.0,
            "total_net": sum(nets),
            "avg_net": round(statistics.mean(nets), 1) if recs else 0.0,
            "median_net": round(statistics.median(nets), 1) if recs else 0.0,
            "best": max(nets) if nets else 0,
            "worst": min(nets) if nets else 0,
            "max_drawdown": self.max_drawdown(),
            "profit_factor": round(gross_profit / gross_loss, 3) if gross_loss > 0 else None,
            "total_clue_spend": sum(r.clue_spend for r in recs),
            "total_entry_fee": sum(r.entry_fee for r in recs),
            "total_final_bid": sum(r.final_bid for r in recs),
            "avg_duration": round(statistics.mean([r.duration for r in recs]), 1) if recs else 0.0,
            "by_venue": by_venue,
            "cumulative": self.cumulative_series(),
        }

    def calibrate(self, records: Optional[list[MatchRecord]] = None) -> dict[str, Any]:
        """Compare predicted distribution with realised box value."""
        recs = [r for r in (records or self.records)
                if r.predicted_mean is not None and r.box_value > 0]
        if not recs:
            return {"n": 0}
        abs_err, ape, within80, within50, bias = [], [], [], [], []
        for r in recs:
            a = float(r.box_value)
            err = abs(float(r.predicted_mean) - a)
            abs_err.append(err)
            ape.append(err / a)
            bias.append((float(r.predicted_mean) - a) / a)
            if r.predicted_p10 is not None and r.predicted_p90 is not None:
                within80.append(1.0 if r.predicted_p10 <= a <= r.predicted_p90 else 0.0)
            if r.predicted_p50 is not None:
                # 50% interval approximation: P25..P75 unavailable here -> use p10/p90 vs p50 band
                pass
        n = len(recs)
        return {
            "n": n,
            "mae": round(statistics.mean(abs_err), 1),
            "mape": round(statistics.mean(ape), 4),
            "bias": round(statistics.mean(bias), 4),
            "coverage_80": round(sum(within80) / len(within80), 4) if within80 else None,
            "mean_actual": round(statistics.mean([r.box_value for r in recs]), 1),
            "mean_predicted": round(statistics.mean([r.predicted_mean for r in recs]), 1),
        }

    # ------------------------------------------------------------------ persistence
    def to_dict(self) -> dict[str, Any]:
        return {"records": [r.to_public() for r in self.records], "summary": self.summary()}

    def save(self, path: Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> "Ledger":
        ledger = cls()
        p = Path(path)
        if not p.exists():
            return ledger
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            for raw in data.get("records", []):
                known = set(MatchRecord.__dataclass_fields__)
                ledger.add(MatchRecord(**{k: v for k, v in raw.items() if k in known}))
        except Exception:
            pass
        return ledger
