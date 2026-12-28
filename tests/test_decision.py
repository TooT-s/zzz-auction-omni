"""决策层的判据：口径、单调性、上限、帕累托、VOI、算子协议。"""
from __future__ import annotations

import os
import time

import pytest

from auction_omni import decision as D
from auction_omni import engine_worker as W


class FakeDist:
    """线性 CDF 的假分布：2M→0, 12M→1；均值 5M。"""

    mean = 5_000_000
    quantiles = {"p10": 2_900_000, "p25": 3_600_000, "p50": 4_900_000,
                 "p75": 6_500_000, "p90": 8_200_000}

    def cdf(self, value: float) -> float:
        return max(0.0, min(1.0, (value - 2_000_000) / 10_000_000))


def test_expected_profit_formula():
    assert D.expected_profit(3_000_000, 5_000_000, 0.5) == pytest.approx(1_000_000)


def test_p_win_is_monotone():
    book = D.OpponentBook()
    vals = [book.p_win(b, 5_000_000) for b in (1_000_000, 3_000_000, 5_000_000, 9_000_000)]
    assert vals == sorted(vals)
    assert vals[0] < 0.35 < vals[-1]


def test_prior_half_at_midpoint():
    book = D.OpponentBook(prior_mid=0.62)
    assert book.p_win(3_100_000, 5_000_000) == pytest.approx(0.5, abs=0.02)


def test_observation_moves_p_win():
    base = D.OpponentBook().p_win(3_600_000, 5_000_000)
    weak = D.OpponentBook()
    for _ in range(6):
        weak.observe(1_200_000, 5_000_000, remaining=3)
    strong = D.OpponentBook()
    for _ in range(6):
        strong.observe(4_400_000, 5_000_000, remaining=3)
    assert weak.p_win(3_600_000, 5_000_000, remaining=3) > base
    assert strong.p_win(3_600_000, 5_000_000, remaining=3) < base


def test_optimal_bid_stays_inside_caps_and_grid():
    adv = D.optimal_bid(FakeDist(), D.OpponentBook(), cap=4_500_000, step=500_000,
                        start_bid=600_000)
    assert adv.bid is not None
    assert 600_000 <= adv.bid <= 4_500_000
    assert (adv.bid - 600_000) % 500_000 == 0 or adv.bid == 4_500_000
    assert adv.expected_profit > 0


def test_optimal_bid_declines_when_cap_above_value():
    """上限高于均值时，期望收益最优点不该等于上限。"""
    adv = D.optimal_bid(FakeDist(), D.OpponentBook(), cap=9_000_000)
    assert adv.bid is not None and adv.bid < 9_000_000


def test_optimal_bid_none_without_headroom():
    """均值只比底价高一点时，期望收益过不了门槛就该不出价。"""
    dist = FakeDist()
    dist.mean = 700_000
    adv = D.optimal_bid(dist, D.OpponentBook(), cap=2_000_000, min_profit=200_000)
    assert adv.bid is None and "门槛" in adv.reason


def test_pareto_front_is_nondominated():
    advs = [D.BidAdvice(b, 1_000_000 + b // 10, 0.5, 1.0 - b / 10_000_000, 5e6, 1e7)
            for b in (1_000_000, 2_000_000, 3_000_000)]
    front = D.pareto_front(advs)
    assert front
    for a in front:
        assert not any(
            b.expected_profit >= a.expected_profit and b.p_loss <= a.p_loss
            and (b.expected_profit > a.expected_profit or b.p_loss < a.p_loss)
            for b in advs
        )


def test_voi_negative_when_clue_changes_nothing():
    book = D.OpponentBook()
    res = D.voi_by_outcomes(FakeDist(), [(1.0, FakeDist())], cost=200_000, book=book,
                            cap=4_500_000)
    assert res["expected_gain"] == pytest.approx(0.0, abs=1.0)
    assert res["voi"] == pytest.approx(-200_000, abs=1.0)
    assert res["worth_it"] is False


def test_voi_positive_when_clue_lifts_value():
    better = FakeDist()
    better.mean = 8_000_000
    res = D.voi_by_outcomes(FakeDist(), [(1.0, better)], cost=200_000,
                            book=D.OpponentBook(), cap=8_000_000)
    assert res["expected_gain"] > 0
    assert res["worth_it"] is True


# ---------------------------------------------------------------- 算子协议
def test_worker_ping():
    res = W.handle('{"id": 1, "op": "ping", "payload": {}}')
    assert res["ok"] is True
    assert res["result"]["algo_epoch"] >= 1
    assert "advise" in res["result"]["ops"]


def test_worker_advise_roundtrip():
    line = ('{"id": 7, "op": "advise", "payload": {"cap": 4500000, "sims": 300, '
            '"seed": 3, "reveals": [{"w": 2, "h": 2, "q": "A", "c": "D"}]}}')
    res = W.handle(line)
    assert res["ok"] is True
    assert res["result"]["distribution"]["mean"] > 0
    assert res["result"]["advice"]["cap"] == 4_500_000


def test_worker_unknown_op_and_bad_json():
    assert W.handle('{"id": 2, "op": "nope"}')["ok"] is False
    assert W.handle("not json")["ok"] is False


def test_worker_reports_errors_instead_of_raising():
    res = W.handle('{"id": 3, "op": "advise", "payload": {"clues": [{"kind": "avg"}]}}')
    assert "ok" in res  # 要么算出来，要么把错误说清楚


def test_client_returns_none_for_missing_binary():
    from auction_omni.engine_client import EngineClient

    missing = os.path.join(os.environ.get("TEMP", "."), "definitely-not-here-xyz.exe")
    client = EngineClient(command=missing, timeout=0.5)
    t0 = time.time()
    assert client.request("ping", {}) is None
    assert client.request("advise", {"cap": 1}) is None
    assert time.time() - t0 < 5
    client.stop()
