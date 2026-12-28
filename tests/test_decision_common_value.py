"""§5.2 共同价值的判据：收缩值的方向与夹取、出价不越上限、口径与既有路径一致。"""
from __future__ import annotations

import pytest

from auction_omni import decision as D


class FakeDist:
    """均值 5M，P10=3.6M / P25=4.2M / P90=6.4M（键名与 ``probability.Distribution`` 同为大写）。"""

    mean = 5_000_000
    quantiles = {"P10": 3_600_000, "P25": 4_200_000, "P50": 4_900_000,
                 "P75": 5_600_000, "P90": 6_400_000}

    def cdf(self, value: float) -> float:
        return max(0.0, min(1.0, (value - 2_000_000) / 6_000_000))


class NoQuantiles:
    mean = 5_000_000
    quantiles = {}

    def cdf(self, value: float) -> float:
        return 0.5


def test_winner_curse_is_below_mean_and_above_p25():
    value = D.winner_curse_value(FakeDist())
    # σ ≈ (6.4M−3.6M)/2.563 ≈ 1.092M，0.25σ ≈ 273k → ≈ 4.727M
    assert 4_200_000 <= value <= 5_000_000
    assert value == pytest.approx(4_727_000, rel=0.01)


def test_zero_shrinkage_returns_mean():
    assert D.winner_curse_value(FakeDist(), shrinkage=0.0) == pytest.approx(5_000_000)


def test_shrinkage_is_monotone_and_clamped_at_p25():
    values = [D.winner_curse_value(FakeDist(), shrinkage=k) for k in (0.0, 0.25, 0.5, 1.0, 2.0)]
    assert values == sorted(values, reverse=True)
    assert min(values) == pytest.approx(4_200_000)  # 夹在 P25，不许一路砍穿


def test_missing_quantiles_falls_back_to_mean():
    assert D.winner_curse_value(NoQuantiles()) == pytest.approx(5_000_000)


def test_optimal_bid_value_override_changes_expected_profit():
    book = D.OpponentBook()
    base = D.optimal_bid(FakeDist(), book, cap=5_000_000)
    shrunk = D.optimal_bid(FakeDist(), book, cap=5_000_000, value=4_000_000)
    assert base.bid is not None and shrunk.bid is not None
    # 估值更低时最优出价不会更高（更少见"赢"，宁可低一点）
    assert shrunk.bid <= base.bid
    assert shrunk.mean_value == pytest.approx(4_000_000)


def test_common_value_bid_respects_cap_and_explains_itself():
    advice = D.common_value_bid(FakeDist(), D.OpponentBook(), cap=4_800_000)
    assert advice.bid is None or advice.bid <= 4_800_000
    assert "共同价值上限" in advice.reason


def test_margin_lowers_the_ceiling():
    plain = D.common_value_bid(FakeDist(), D.OpponentBook(), cap=5_000_000)
    guarded = D.common_value_bid(FakeDist(), D.OpponentBook(), cap=5_000_000, margin=0.2)
    assert guarded.mean_value < plain.mean_value
    assert "安全边际" in guarded.reason
    assert guarded.bid is None or plain.bid is None or guarded.bid <= plain.bid


def test_degenerate_cap_returns_no_bid():
    advice = D.common_value_bid(FakeDist(), D.OpponentBook(), cap=0)
    assert advice.bid is None
    assert "上限" in advice.reason
