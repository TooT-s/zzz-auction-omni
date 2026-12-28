"""整数格点收紧的判据。

覆盖三件容易悄悄失效的事：
1. tick/量子推导本身（显示精度与单价格点分开）；
2. 区间只在**与图鉴相容**时生效（矛盾的线索必须被丢弃，而不是硬拧出假精确）；
3. 收紧后的分布确实被拉向区间（用 S×2 均价 90 万这个能锁死总额的例子）。
"""

from __future__ import annotations

import pytest

from auction_omni import lattice, probability


def test_infer_tick_by_magnitude():
    assert lattice.infer_tick(3_000_000) == 1_000
    assert lattice.infer_tick(325_830) == 100
    assert lattice.infer_tick(96_000) == 10
    assert lattice.infer_tick(800, is_avg=True) == 1
    assert lattice.infer_tick(800, is_avg=False) == 0


def test_total_interval_and_candidates():
    iv = lattice.total_interval(1_200_000, 6, tick=100, quantum=500)
    assert iv == (7_199_500, 7_200_500)
    got = lattice.candidates(1_200_000, 6, tick=100, quantum=500, limit=3)
    assert got[0] == 7_200_000 and all(7_199_500 <= c <= 7_200_500 for c in got)
    assert lattice.total_interval(0, 0) is None
    assert lattice.total_interval(100, 2, tick=0, quantum=1_000) is None  # 无格点可落


def test_derive_quantum_matches_catalog():
    qmap = lattice.derive_quantum(probability.load_items())
    # 与上游公开常量独立对上：C/B=50、A=500、S=1000、Z=50000
    assert qmap[lattice.QUALITY_KEYS["C"]] == 50
    assert qmap[lattice.QUALITY_KEYS["A"]] == 500
    assert qmap[lattice.QUALITY_KEYS["S"]] == 1_000
    assert qmap[lattice.QUALITY_KEYS["Z"]] == 50_000


def test_tightening_moves_distribution_to_interval():
    clues = [
        probability.Clue(kind="quality_count", value=2, quality="S"),
        probability.Clue(kind="avg", value=900_000, quality="S"),
    ]
    dist = probability.simulate(clues=clues, sims=1200, seed=11)
    assert dist.tightened is True
    assert dist.intervals and dist.intervals[0][:2] == ("q", "S")
    lo, hi = dist.intervals[0][2], dist.intervals[0][3]
    assert lo == hi == 1_800_000  # 均价 90 万 × 2 件，S 量子 1000 → 总额锁死
    assert dist.tight_fail < 0.2
    # 硬约束下盒值必须显著高于"只当软权重"的旧口径
    loose = probability.simulate(
        clues=[probability.Clue(kind="quality_count", value=2, quality="S")], sims=1200, seed=11
    )
    assert dist.mean > loose.mean


def test_inconsistent_avg_clue_is_dropped():
    """A×6 均价 120 万 → 总额 719 万，而 A 池 6 件上限 360 万：必须丢弃，不许硬拧。"""
    clues = [
        probability.Clue(kind="quality_count", value=6, quality="A"),
        probability.Clue(kind="avg", value=1_200_000, quality="A"),
    ]
    dist = probability.simulate(clues=clues, sims=600, seed=3)
    assert dist.intervals == ()
    assert dist.tightened is False
    assert dist.tight_fail == 0.0


@pytest.mark.parametrize("count", [1, 2, 3])
def test_snap_is_on_lattice(count):
    got = lattice.snap(500_000, count, tick=10, quantum=500)
    assert got is not None and got % 500 == 0
    assert lattice.in_interval(got, lattice.total_interval(500_000, count, tick=10, quantum=500))
