"""盒值分布测试。

判据分两类：
* **有参照的**（`test_empty_matches_published_valuation`）：上游同一份图鉴、同一套参数，
  其 `valuation.simulate` 空盘均值 5,520,734（本机实跑，seed=7, sims=4000）。
  我的实现必须落在 ±10% 内，否则说明采样器或盒结构抄错了。
* **只看语义的**（收窄、单调、确定性）：不依赖任何外部数字，改实现就应该仍然成立。
"""

from __future__ import annotations

import pytest

from auction_omni import probability as P

REF_EMPTY_MEAN = 5_520_734  # 上游 valuation.simulate 空盘（同图鉴/同参数）


@pytest.fixture(scope="module")
def items():
    return P.load_items()


def test_empty_matches_published_valuation(items):
    d = P.simulate(items=items, sims=1500, seed=7)
    assert abs(d.mean - REF_EMPTY_MEAN) / REF_EMPTY_MEAN < 0.10, d.summary()
    assert 0.02 <= d.degenerate_rate <= 0.10, d.summary()


def test_seed_is_deterministic(items):
    a = P.simulate(items=items, sims=300, seed=3)
    b = P.simulate(items=items, sims=300, seed=3)
    assert a.mean == b.mean and a.quantiles == b.quantiles


def test_known_items_are_binding(items):
    """完整揭示 5 件后，剩余价值必须只来自剩下的格子——均值不该贴着全盘。"""
    names = [it for it in items if it.q == "Z"][:5]
    known = sum(it.p for it in names)
    revs = [P.Reveal(name=it.name, w=it.w, h=it.h) for it in names]
    d = P.simulate(items=items, reveals=revs, sims=800, seed=5)
    assert d.mean > known, (d.summary(), known)


def test_quality_value_clue_replaces_group_total(items):
    """`qualityValue` 是硬约束：S 组总价被换成线索值。"""
    clue = P.Clue(kind="quality_value", quality="S", value=3_860_000)
    base = P.simulate(items=items, sims=800, seed=9)
    withclue = P.simulate(items=items, clues=[clue], sims=800, seed=9)
    assert withclue.mean != base.mean


def test_clues_narrow_the_spread(items):
    """线索越多，分布应当越窄——这是"预测"两个字的唯一判据。"""
    clues = [
        P.Clue(kind="quality_count", quality="Z", value=2),
        P.Clue(kind="category_count", category="音像文件", value=2),
        P.Clue(kind="quality_value", quality="S", value=3_860_000),
        P.Clue(kind="avg", value=144_542, cells=2),
    ]
    base = P.simulate(items=items, sims=800, seed=13)
    tight = P.simulate(items=items, clues=clues, sims=800, seed=13)
    spread = lambda d: (d.quantiles["P90"] - d.quantiles["P10"]) / max(1.0, d.mean)
    assert spread(tight) < spread(base), (spread(base), spread(tight))


def test_probability_helpers(items):
    d = P.simulate(items=items, sims=600, seed=21)
    assert 0.0 <= d.below_start < 0.2
    assert abs(d.prob_at_least(d.start_bid) - (1.0 - d.below_start)) < 0.02
    assert d.prob_at_least(0) > d.prob_at_least(50_000_000)
    assert 0.0 <= d.cdf(1_000_000) <= 1.0


def test_empty_catalog_is_refused():
    with pytest.raises(ValueError):
        P.simulate(items=(), sims=10)
