#!/usr/bin/env python3
"""离线回放：在**同一套信念**下比较"固定 70% 估值"与"期望收益 argmax"两种出价规则。

必须先读清楚这个实验能证什么、不能证什么：

* **能证**：给定同一份分位点，多花一步算 `argmax_b P_win(b)·(E[V]−b)` 是否比
  "拍脑袋按 P50 的 70% 出价"更赚——这是决策规则的比较。
* **不能证**：估值准不准。"真值" V 是从我们自己的估值分布反采样出来的，
  所以"估值误差 < 15%"这条验收**它给不出**，那需要真局真值。
* 对手是三种硬启发式（狙击 / 激进 / 躺平），不是学出来的类型；
  抢拍费按"我们回答了几次对手加价"记在对应回合上，这是一个**假设**，不是实测规则。

因此输出里每条指标都带 `assumption` 字段，别把它当实盘成绩。
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))  # 扫描根：包 auction_omni 在父目录

from auction_omni import const  # noqa: E402
from auction_omni import decision as D  # noqa: E402
from auction_omni import probability as P  # noqa: E402

# 反采样用的分位点（只用发布出来的那五个 + 两端锚点）
_ANCHORS = ((0.0, 0.0), (0.10, "P10"), (0.25, "P25"), (0.50, "P50"),
            (0.75, "P75"), (0.90, "P90"))

# 三种"信息状态"。它们不是从真实对局里采的，而是用**线索的多少**代表三种局面：
# 空盘（什么都没看到）、半局（知道品质/品类/一个总价）、后段（多了两条均价线索）。
SCENARIOS: dict[str, tuple] = {
    "empty": (),
    "half": (
        P.Clue(kind="quality_count", quality="Z", value=2),
        P.Clue(kind="category_count", category="音像文件", value=2),
        P.Clue(kind="quality_value", quality="S", value=3_860_000),
    ),
    "clued": (
        P.Clue(kind="quality_count", quality="Z", value=2),
        P.Clue(kind="category_count", category="音像文件", value=2),
        P.Clue(kind="quality_value", quality="S", value=3_860_000),
        P.Clue(kind="quality_count", quality="A", value=6),
        P.Clue(kind="avg", value=144_542, cells=2),
        P.Clue(kind="avg", value=96_000, cells=2),
    ),
}


def sample_value(dist, rng: random.Random) -> float:
    """按分位点做分段线性反采样。透明、可复现，不假装知道分布形状。"""
    q = {k: float(dist.quantiles.get(k, dist.mean)) for _, k in _ANCHORS if isinstance(k, str)}
    points: list[tuple[float, float]] = [(0.0, 0.0)]
    for prob, key in _ANCHORS[1:]:
        points.append((prob, q[key]))
    points.append((1.0, q["P90"] * 1.35))
    u = rng.random()
    for (p0, v0), (p1, v1) in zip(points, points[1:]):
        if u <= p1:
            span = p1 - p0
            w = 0.0 if span <= 0 else (u - p0) / span
            return v0 + (v1 - v0) * w
    return points[-1][1]


def round_to_step(amount: float, step: int, floor: int) -> int:
    """把出价对齐到该场次的合法阶梯，并且不低于起拍。"""
    step = max(1, int(step))
    value = max(int(amount), int(floor))
    return int(round(value / step)) * step if value % step else value


@dataclass
class Match:
    value: float
    our_bid: int | None
    rival_best: int
    won: bool
    gross: float
    fees: float
    bank_after: float


@dataclass
class Report:
    rule: str
    arena: str
    matches: int
    wins: int
    gross: float
    fees: float
    net: float
    max_drawdown: float
    bankrupt: int
    avg_bid_ratio: float
    avg_p_below: float = 0.0
    assumption: str = "真值来自本包估值分布；抢拍费按回答次数估"
    series: list[float] = field(default_factory=list)

    def summary(self) -> dict:
        return {
            "rule": self.rule,
            "arena": self.arena,
            "matches": self.matches,
            "wins": self.wins,
            "avg_win_margin": round(self.gross / self.wins) if self.wins else 0,
            "win_rate": round(self.wins / max(1, self.matches), 4),
            "net": round(self.net),
            "net_per_match": round(self.net / max(1, self.matches)),
            "net_per_hour": round(self.net / max(1, self.matches) * (3600 / 20)),
            "fees": round(self.fees),
            "max_drawdown": round(self.max_drawdown),
            "bankrupt": self.bankrupt,
            "avg_bid_ratio": round(self.avg_bid_ratio, 4),
            "avg_p_below": round(self.avg_p_below, 4),
            "assumption": self.assumption,
        }


def _rival_ceilings(rng: random.Random, value: float, kinds: tuple[str, ...]) -> list[int]:
    out: list[int] = []
    for kind in kinds:
        if kind == "sniper":
            out.append(int(value * rng.uniform(0.88, 1.06)))
        elif kind == "aggressive":
            out.append(int(value * rng.uniform(1.10, 1.35)))
        else:  # passive
            out.append(int(value * rng.uniform(0.60, 0.85)))
    return out


def run_rule(rule: str, *, arena: str, dist, matches: int, seed: int,
             bank0: float | None = None, rivals: tuple[str, ...] = ("sniper", "passive"),
             min_profit: float = 0.0) -> Report:
    arena = const.canonical_arena(arena)
    step = const.ARENA_BID_STEPS[arena]
    floor = const.ARENA_MIN_START_BIDS[arena]
    fee_entry = const.ARENA_ENTRY_FEES[arena]
    snipe = const.ARENA_SNIPE_FEES.get(arena, (0, 0, 0))
    bank = float(bank0 if bank0 is not None else max(8 * dist.mean, 1_000_000))
    rng = random.Random(seed)
    wins = 0
    gross = 0.0
    fees = 0.0
    peak = bank
    drawdown = 0.0
    bankrupt = 0
    bid_ratios: list[float] = []
    p_below: list[float] = []
    series: list[float] = []

    for _ in range(matches):
        if bank < fee_entry + floor:
            bankrupt += 1
            series.append(bank)
            continue
        value = sample_value(dist, rng)
        ceilings = _rival_ceilings(rng, value, rivals)
        rival_best = max(ceilings) if ceilings else 0

        # 赛前把"对手已经出到哪"喂给同一个 book，两种规则看到的信息一样
        book = D.OpponentBook()
        if rival_best:
            book.observe(rival_best, float(dist.mean), remaining=1)

        cap = int(min(bank * 0.8, max(dist.quantiles.get("P75", dist.mean) * 1.2, floor)))
        if rule == "fixed70":
            bid = round_to_step(0.70 * float(dist.quantiles.get("P50", dist.mean)), step, floor)
            bid = bid if bid <= cap else None
        elif rule == "p25cap":
            # 只允许出到 P25 的 85%：赢家诅咒的直接对策——赢下来也几乎不会亏
            raw = min(0.70 * float(dist.quantiles.get("P50", dist.mean)),
                      0.85 * float(dist.quantiles.get("P25", dist.mean)))
            bid = round_to_step(raw, step, floor)
            bid = bid if bid <= cap else None
        elif rule == "tight":
            # 贴着区间下界出价：b = 0.93·P25。要在"对手按值出价"的场里赢且不亏，
            # 必须同时满足 rival_max < b < V，也就是 V 只比下界高一点点。
            raw = 0.93 * float(dist.quantiles.get("P25", dist.mean))
            bid = round_to_step(raw, step, floor)
            bid = bid if bid <= cap else None
        else:
            bid = D.optimal_bid(dist, book, cap=cap, remaining=1, step=step,
                                start_bid=floor, min_profit=min_profit).bid
        if bid is None:
            bank -= fee_entry
            fees += fee_entry
            series.append(bank)
            continue

        bid_ratios.append(bid / max(1.0, float(dist.mean)))
        p_below.append(D.loss_probability(bid, dist.cdf))
        won = bid > rival_best
        fee_snipe = 0
        if won:
            # 假设：每回答一次对手加价，就付对应回合的抢拍费
            answered = min(len(snipe), max(0, len(ceilings)))
            fee_snipe = sum(snipe[:answered])
        cost = fee_entry + fee_snipe
        if won:
            plain = value - bid
            profit = plain - cost
            wins += 1
            gross += plain
            fees += cost
        else:
            profit = -cost
            fees += cost
        bank += profit
        peak = max(peak, bank)
        drawdown = max(drawdown, peak - bank)
        series.append(bank)

    return Report(rule=rule, arena=arena, matches=matches, wins=wins, gross=gross,
                  fees=fees, net=gross - fees, max_drawdown=drawdown, bankrupt=bankrupt,
                  avg_bid_ratio=(sum(bid_ratios) / len(bid_ratios)) if bid_ratios else 0.0,
                  avg_p_below=(sum(p_below) / len(p_below)) if p_below else 0.0,
                  series=series)


def compare(*, arena: str, sims: int, matches: int, seed: int,
            rivals: tuple[str, ...], min_profit: float = 0.0,
            rules: tuple[str, ...] = ("fixed70", "argmax", "tight"),
            scenario: str = "empty") -> dict:
    items = P.load_items()
    clues = SCENARIOS.get(scenario, ())
    dist = P.simulate(items=items, clues=clues or None, sims=sims, seed=seed)
    out = {}
    for rule in rules:
        rep = run_rule(rule, arena=arena, dist=dist, matches=matches, seed=seed,
                       rivals=rivals, min_profit=min_profit)
        out[rule] = rep.summary()
    out["belief"] = {"mean": round(dist.mean), "p25": round(dist.quantiles["P25"]),
                     "p50": round(dist.quantiles["P50"]), "p75": round(dist.quantiles["P75"]),
                     "sims": sims, "seed": seed}
    out["rivals"] = list(rivals)
    out["scenario"] = scenario
    out["assumption"] = "真值从本包估值分布反采样；对手为硬启发式；抢拍费按回答次数估"
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="离线回放：fixed70 vs argmax")
    ap.add_argument("--arena", default="upstart")
    ap.add_argument("--sims", type=int, default=1500)
    ap.add_argument("--matches", type=int, default=300)
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--min-profit", type=float, default=0.0)
    ap.add_argument("--scenario", default="empty", choices=sorted(SCENARIOS))
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    res = compare(arena=args.arena, sims=args.sims, matches=args.matches, seed=args.seed,
                  rivals=("sniper", "passive"), min_profit=args.min_profit,
                  scenario=args.scenario)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    arena_name = const.ARENA_DISPLAY_NAMES[const.canonical_arena(args.arena)]
    print(f"== {arena_name} / 信息状态={res['scenario']} belief: mean={res['belief']['mean']:,} "
          f"p25={res['belief']['p25']:,} p50={res['belief']['p50']:,} ==")
    print(f"{'规则':<10}{'胜率':>8}{'净利/局':>12}{'净利/小时':>14}{'回撤':>12}{'破产':>6}"
          f"{'出价/均值':>10}{'P(V≤出价)':>11}{'赢时毛利':>12}")
    for rule in ("fixed70", "argmax", "tight"):
        if rule not in res:
            continue
        s = res[rule]
        print(f"{rule:<10}{s['win_rate']:>8.1%}{s['net_per_match']:>12,}{s['net_per_hour']:>14,}"
              f"{s['max_drawdown']:>12,}{s['bankrupt']:>6}{s['avg_bid_ratio']:>10.3f}"
          f"{s['avg_p_below']:>11.1%}{s['avg_win_margin']:>12,}")
    print("净利/小时 = 净利/局 × (3600/20 s)，只用于同口径比较，不是实盘产出预估")
    print(f"\n口径：{res['assumption']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
