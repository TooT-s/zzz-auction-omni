"""估值上下界 + 报价策略 + 可信度台账 + 回放。"""
from __future__ import annotations

import json

from auction_omni import backtest, strategy, truth, valuation


def _items() -> tuple[valuation.Item, ...]:
    return (
        valuation.Item(1, "贝壳", "收藏", "C", 1, 1, 1_000),
        valuation.Item(2, "徽章", "收藏", "B", 1, 1, 20_000),
        valuation.Item(3, "雕像", "摆件", "S", 2, 2, 300_000),
    )


def test_subset_bounds_exact_knapsack():
    bounds = valuation.subset_bounds(_items(), 2)
    assert bounds is not None and bounds.exact is True
    # 只有一件 1×1 便宜货，所以 2 格只能由「贝壳 + 徽章」凑成，上下界重合
    assert bounds.lo == bounds.hi == 21_000
    bounds4 = valuation.subset_bounds(_items(), 4)
    # 4 格只能由那一件 2×2 独占，所以上下界也重合
    assert bounds4 is not None and bounds4.lo == bounds4.hi == 300_000


def test_subset_bounds_marks_inexact_when_capacity_unreachable():
    only_big = (valuation.Item(3, "雕像", "摆件", "S", 2, 2, 300_000),)
    bounds = valuation.subset_bounds(only_big, 1)
    assert bounds is not None and bounds.exact is False
    assert bounds.lo == bounds.hi == bounds.mean


def test_filter_and_verdict():
    pool = valuation.filter_items(_items(), max_value=30_000)
    assert len(pool) == 2
    bounds = valuation.subset_bounds(pool, 2)
    assert valuation.verdict(bounds, 21_000) == "profit_even_worst"   # 最坏也赚
    assert valuation.verdict(bounds, 30_000) == "loss_even_best"       # 最好也亏
    assert valuation.verdict(None, 1) == "unknown"


def test_walk_away_price_never_exceeds_budget():
    cap = strategy.walk_away_price(hi=1_000_000, cost_so_far=100_000, budget=400_000,
                                   risk="conservative")
    assert cap == 300_000              # 预算限制更紧
    cap2 = strategy.walk_away_price(hi=1_000_000, cost_so_far=0, budget=5_000_000,
                                    risk="conservative")
    assert cap2 == 850_000             # 15% 准备金


def test_plan_final_styles():
    base = dict(hi=1_000_000, lo=400_000, current_highest=100_000, step=50_000,
                remaining_rounds=4, cost_so_far=0, budget=2_000_000, risk="balanced")
    gradual = strategy.plan_final_bid(style="gradual", **base)
    insurance = strategy.plan_final_bid(style="insurance", **base)
    cover = strategy.plan_final_bid(style="cover", **base)
    assert gradual.is_bid and insurance.is_bid and cover.is_bid
    assert insurance.target == 150_000                 # 最低一口
    assert gradual.target >= insurance.target
    assert cover.target >= gradual.target
    assert all(p.target <= p.walk_away for p in (gradual, insurance, cover))


def test_plan_final_refuses_when_ceiling_below_highest():
    plan = strategy.plan_final_bid(hi=100_000, lo=10_000, current_highest=95_000, step=50_000,
                                   remaining_rounds=1, cost_so_far=0, budget=100_000)
    assert plan.action == "hold"
    plan2 = strategy.plan_final_bid(hi=0, lo=0, current_highest=0, step=1,
                                    remaining_rounds=1, cost_so_far=0, budget=0)
    assert plan2.action == "abandon"


def test_plan_clue_bid_respects_margin_and_cap():
    ok = strategy.plan_clue_bid(expected_gain=100_000, current_price=10_000, step=5_000,
                                budget_left=1_000_000)
    assert ok.is_bid and ok.target == 15_000 and ok.walk_away == 80_000
    capped = strategy.plan_clue_bid(expected_gain=100_000, current_price=10_000, step=5_000,
                                    budget_left=1_000_000, max_clue_bid=12_000)
    assert capped.action == "hold"


def test_truth_ledger_weight_and_shrink(tmp_path):
    ledger = truth.TruthLedger(tmp_path / "truth.jsonl")
    assert ledger.weight("final_value") == 0.5          # 无样本时不装自信
    ledger.record(truth.Prediction("m1", "final_value", 100_000))
    assert ledger.settle("m1", {"final_value": 105_000}) == 1
    assert ledger.accuracy("final_value") == 1.0
    assert ledger.weight("final_value") == 1.0
    lo, hi = ledger.shrink(0, 1000, "final_value")
    assert (lo, hi) == (500, 500)                        # 完全可信 → 收到中值

    reloaded = truth.TruthLedger(tmp_path / "truth.jsonl")
    assert reloaded.summary()["settled"] == 1


def test_backtest_ranks_by_net_per_minute(tmp_path):
    journal = tmp_path / "journal.jsonl"
    rows = [
        {"kind": "settlement", "style": "gradual", "net": 200_000, "won": True, "seconds": 120},
        {"kind": "settlement", "style": "gradual", "net": -50_000, "won": False, "seconds": 120},
        {"kind": "settlement", "style": "insurance", "net": 300_000, "won": True, "seconds": 300},
        {"kind": "anomaly", "style": "gradual", "reason": "x"},
    ]
    journal.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    buckets = backtest.replay(journal)
    ranked = backtest.rank(buckets)
    # insurance：300k/300s = 60k/分钟；gradual：150k/240s = 37.5k/分钟
    assert ranked[0].style == "insurance"
    assert buckets["gradual"].matches == 2 and buckets["gradual"].anomalies == 1
    assert buckets["gradual"].net == 150_000
    assert "回放对比" in backtest.report(buckets)
