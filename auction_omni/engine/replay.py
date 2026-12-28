"""Offline replay / calibration helpers over a persisted run (latest_run.json)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional


def load_run(path: Path | str) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def replay_summary(run: dict[str, Any]) -> dict[str, Any]:
    """Summarise a run: PnL, calibration, per-match rows and event counts."""
    matches = run.get("matches", [])
    events = run.get("events", [])
    kind_counts: dict[str, int] = {}
    for e in events:
        kind_counts[e.get("kind", "?")] = kind_counts.get(e.get("kind", "?"), 0) + 1
    cal = run.get("calibration") or {}
    rows = []
    for m in matches:
        rows.append({
            "match_id": m.get("match_id"), "won": m.get("won"), "net": m.get("net"),
            "box_value": m.get("box_value"), "final_bid": m.get("final_bid"),
            "clue_spend": m.get("clue_spend"), "pred_mean": m.get("predicted_mean"),
            "pred_p10": m.get("predicted_p10"), "pred_p50": m.get("predicted_p50"),
            "pred_p90": m.get("predicted_p90"), "confidence": m.get("confidence"),
            "faults": m.get("faults"), "clues": m.get("clues_confirmed"),
        })
    return {
        "run_id": run.get("run_id"), "label": run.get("label"),
        "matches": len(matches), "summary": run.get("summary"),
        "calibration": cal, "event_kinds": kind_counts, "rows": rows,
        "wallet_start": run.get("wallet_start"), "wallet_end": run.get("wallet_end"),
    }


def compare_runs(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for r in runs:
        s = r.get("summary") or {}
        out.append({
            "run_id": r.get("run_id"), "label": r.get("label"),
            "matches": s.get("matches"), "total_net": s.get("total_net"),
            "avg_net": s.get("avg_net"), "win_rate": s.get("win_rate"),
            "max_drawdown": s.get("max_drawdown"),
            "mape": (r.get("calibration") or {}).get("mape"),
            "coverage_80": (r.get("calibration") or {}).get("coverage_80"),
        })
    return out
