"""Command line entry: python -m omni.cli <command>."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional

from . import __version__
from .agent import AuctionAgent
from .clues import parse_clue
from .config import OmniConfig, get_prior
from .models import BoardItem, Clue, ClueCard
from .valuation import ValuationEngine, ValuationRequest


def _p(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=1, default=str))


def cmd_doctor(args: argparse.Namespace) -> int:
    from .catalog import DEFAULT_CATALOG
    print(f"zzz-auction-omni {__version__}")
    print(f"catalog items: {len(DEFAULT_CATALOG.items)}  shapes: {len(DEFAULT_CATALOG.shapes)}")
    for v in ("dazhong", "xingui", "fuhao"):
        prior = get_prior(v, args.prior_set)
        print(f"  prior[{args.prior_set}][{v}]: alpha={prior['alpha']} tier_probs={prior['tier_probs']}")
    try:
        import numpy
        print(f"numpy: {numpy.__version__}")
    except Exception as exc:
        print(f"numpy missing: {exc}")
    return 0


def cmd_estimate(args: argparse.Namespace) -> int:
    clues = [parse_clue(t) for t in args.clue or []]
    board: list[BoardItem] = []
    for spec in args.reveal or []:
        # format: r,c,h,w,quality,category(optional),exact_id(optional)
        parts = spec.split(",")
        r, c, h, w = (int(x) for x in parts[0:4])
        q = parts[4] if len(parts) > 4 and parts[4] else None
        cat = parts[5] if len(parts) > 5 and parts[5] else None
        exact = int(parts[6]) if len(parts) > 6 and parts[6] else None
        board.append(BoardItem(r, c, h, w, q, cat, exact, True))
    eng = ValuationEngine()
    post = eng.estimate(ValuationRequest(
        venue=args.venue, board=board, clues=clues, sims=args.sims,
        seed=args.seed, prior_set=args.prior_set,
    ))
    out = post.to_public()
    out["example_break_even"] = {
        "price": args.price,
        "prob": round(post.break_even_prob(args.price, args.spent, args.entry), 4),
        "ev": round(post.expected_net(args.price, args.spent, args.entry), 1),
    } if args.price is not None else None
    _p(out)
    return 0


def cmd_final(args: argparse.Namespace) -> int:
    from .decision import FinalContext
    from .contract import validate_final_ticket
    from .models import Posterior, VENUES
    import numpy as np

    # build a synthetic posterior from quantile inputs (for squick deterministic checks)
    q = {"P10": args.p10, "P25": args.p25, "P50": args.p50, "P75": args.p75, "P90": args.p90}
    qs = {f"P{p}": float(np.quantile([args.p10, args.p25, args.p50, args.p75, args.p90], p / 100.0))
          for p in range(5, 100, 5)}
    vals = np.array([args.p10, args.p25, args.p50, args.p75, args.p90], dtype=float)
    post = Posterior(
        mean=args.mean, std=float(vals.std()), quantiles=qs, bins=[], below_start=0.0,
        sims=1000, valid_sims=1000, valid_rate=1.0, confidence="high",
        low_bound=int(args.p10), high_bound=int(args.p90), revealed_value=0.0,
        revealed_cells=30, unknown_count=20.0, notes=[], benchmark_lines={}, values=vals,
    )
    cfg = OmniConfig(venue=args.venue, strategy=args.strategy, risk=args.risk).validate()
    agent = AuctionAgent(cfg)
    ctx = FinalContext(
        round_num=4, current_highest=args.highest, next_legal_bid=None,
        remaining_bids=args.remaining_bids, seconds_left=args.seconds_left,
        balance=args.balance, spent=args.spent, leading=args.leading,
        ref_min=args.ref_min, user_hard_cap=args.hard_cap,
    )
    ticket = agent.final_ticket(post, ctx)
    ok, why = validate_final_ticket(ticket, VENUES[cfg.venue], cfg.max_final_bid_cap)
    _p({"ticket": ticket.to_public(), "contract_ok": ok, "contract_reason": why})
    return 0


def cmd_simulate(args: argparse.Namespace) -> int:
    from .simulator import run_simulation
    cfg = OmniConfig(
        venue=args.venue, strategy=args.strategy, risk=args.risk, agent=args.agent,
        sims=args.sims, seed=args.seed, min_profit=args.min_profit,
    ).validate()
    res = run_simulation(cfg, matches=args.matches, seed=args.seed, fault_rate=args.fault_rate,
                         persist=args.persist, include_matrix=args.matrix)
    summary = dict(res["summary"])
    print(f"run={res['run_id']} matches={summary['matches']} wins={summary['wins']} "
          f"win_rate={summary['win_rate']} total_net={summary['total_net']:,} "
          f"avg_net={summary['avg_net']:,} max_drawdown={summary['max_drawdown']:,} "
          f"elapsed={res['elapsed_sec']}s")
    print("calibration:", json.dumps(res["calibration"], ensure_ascii=False))
    if args.matrix and res.get("strategy_matrix"):
        print("strategy_matrix:")
        for row in res["strategy_matrix"]:
            print("  ", json.dumps(row, ensure_ascii=False))
    if args.verbose:
        _p({"summary": summary, "calibration": res["calibration"], "market": res["market"]})
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    from .simulator import make_demo_run
    res = make_demo_run(seed=args.seed)
    _p({
        "run_id": res["run_id"], "elapsed_sec": res["elapsed_sec"],
        "summary": res["summary"], "calibration": res["calibration"],
        "strategy_matrix": res.get("strategy_matrix"),
        "risk_matrix": res.get("risk_matrix"),
        "fault_run": {k: res["fault_run"][k] for k in ("matches", "total_net", "win_rate", "faults", "faults_per_match", "contract_violations")},
        "saved": "var/latest_run.json",
    })
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from .server import serve
    serve(host=args.host, port=args.port)
    return 0


def cmd_replay(args: argparse.Namespace) -> int:
    from .replay import load_run, replay_summary
    run = load_run(args.path)
    _p(replay_summary(run))
    return 0


def cmd_snapshot(args: argparse.Namespace) -> int:
    """Build a self-contained HTML snapshot (works offline, no server needed)."""
    import json as _json
    from .server import REPORT_PATH, WEB_DIR
    run_path = Path(args.run) if args.run else Path("var/latest_run.json")
    run = _json.loads(run_path.read_text(encoding="utf-8"))
    report = _json.loads(Path(REPORT_PATH).read_text(encoding="utf-8"))
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    payload = _json.dumps({"run": run, "report": report}, ensure_ascii=False, default=str).replace("</", "<\\/")
    inject = "<script>window.__OMNI_BOOT__ = " + payload + ";</script>\n<script>\nconst S ="
    assert "<script>\nconst S =" in html
    html = html.replace("<script>\nconst S =", inject, 1)
    out = Path(args.out)
    out.write_text(html, encoding="utf-8")
    print(f"snapshot written: {out} ({out.stat().st_size // 1024} KB)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="omni", description="ZZZ auction omni assistant CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("doctor"); d.add_argument("--prior-set", default="cautious"); d.set_defaults(func=cmd_doctor)

    e = sub.add_parser("estimate"); e.add_argument("--venue", default="xingui")
    e.add_argument("--clue", action="append"); e.add_argument("--reveal", action="append")
    e.add_argument("--sims", type=int, default=3000); e.add_argument("--seed", type=int, default=None)
    e.add_argument("--prior-set", default="cautious"); e.add_argument("--price", type=int, default=None)
    e.add_argument("--spent", type=int, default=0); e.add_argument("--entry", type=int, default=50000)
    e.set_defaults(func=cmd_estimate)

    f = sub.add_parser("final"); f.add_argument("--venue", default="xingui")
    f.add_argument("--strategy", default="smart"); f.add_argument("--risk", default="balanced")
    f.add_argument("--mean", type=int, required=True); f.add_argument("--p10", type=int, required=True)
    f.add_argument("--p25", type=int, required=True); f.add_argument("--p50", type=int, required=True)
    f.add_argument("--p75", type=int, required=True); f.add_argument("--p90", type=int, required=True)
    f.add_argument("--highest", type=int, default=None); f.add_argument("--remaining-bids", type=int, default=4)
    f.add_argument("--seconds-left", type=int, default=4); f.add_argument("--balance", type=int, default=None)
    f.add_argument("--spent", type=int, default=0); f.add_argument("--leading", action="store_true")
    f.add_argument("--ref-min", type=int, default=None); f.add_argument("--hard-cap", type=int, default=0)
    f.set_defaults(func=cmd_final)

    s = sub.add_parser("simulate"); s.add_argument("--venue", default="xingui")
    s.add_argument("--strategy", default="smart"); s.add_argument("--risk", default="balanced")
    s.add_argument("--agent", default="yeshunguang"); s.add_argument("--matches", type=int, default=24)
    s.add_argument("--seed", type=int, default=7); s.add_argument("--sims", type=int, default=2000)
    s.add_argument("--fault-rate", type=float, default=0.0); s.add_argument("--min-profit", type=int, default=0)
    s.add_argument("--persist", action="store_true"); s.add_argument("--matrix", action="store_true")
    s.add_argument("--verbose", action="store_true"); s.set_defaults(func=cmd_simulate)

    dm = sub.add_parser("demo"); dm.add_argument("--seed", type=int, default=7); dm.set_defaults(func=cmd_demo)

    sv = sub.add_parser("serve"); sv.add_argument("--host", default="127.0.0.1"); sv.add_argument("--port", type=int, default=8770)
    sv.set_defaults(func=cmd_serve)

    rp = sub.add_parser("replay"); rp.add_argument("path"); rp.set_defaults(func=cmd_replay)

    sn = sub.add_parser("snapshot"); sn.add_argument("--run", default=None)
    sn.add_argument("--out", default="var/console_snapshot.html"); sn.set_defaults(func=cmd_snapshot)
    return p


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
