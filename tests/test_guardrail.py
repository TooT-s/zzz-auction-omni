"""护栏四道闸的判据：任一条件成立都必须拒绝，且理由要能对上具体那道闸。"""

from __future__ import annotations

import pytest

from auction_omni import guardrail
from auction_omni.probability import Clue, simulate


@pytest.fixture(scope="module")
def dist():
    return simulate(clues=[Clue(kind="quality_count", value=2, quality="S"),
                           Clue(kind="avg", value=900_000, quality="S")], sims=800, seed=5)


def test_all_pass(dist):
    v = guardrail.check(bid=int(dist.quantiles["P25"]), dist=dist, cap=int(dist.quantiles["P75"]))
    assert v.allowed is True and v.reasons == ()


def test_r1_cap(dist):
    v = guardrail.check(bid=int(dist.quantiles["P75"]) + 500_000, dist=dist, cap=int(dist.quantiles["P75"]))
    assert not v.allowed and v.reasons[0].startswith("R1_cap_")


def test_r2_max_loss(dist):
    bid = int(dist.quantiles["P25"]) + 1_000_000
    v = guardrail.check(bid=bid, dist=dist, max_loss_ratio=0.05, bank=10_000_000)
    assert not v.allowed and any(r.startswith("R2_max_loss_") for r in v.reasons)


def test_r3_confidence(dist):
    v = guardrail.check(bid=1_000_000, dist=dist, min_confidence=0.8, confidence=0.5)
    assert not v.allowed and any(r.startswith("R3_confidence_") for r in v.reasons)


def test_r4_premium_net(dist):
    # 造一个"远超 P50、赢面又低"的场景：超价惩罚吃光期望收益
    bid = int(dist.quantiles["P90"]) + 2_000_000
    v = guardrail.check(bid=bid, dist=dist, p_win=0.01, premium_weight=1.25)
    assert not v.allowed and any(r.startswith("R4_net_") for r in v.reasons)
    assert v.detail["premium"] > 0


def test_parse_confidence_penalties():
    assert guardrail.parse_confidence({}) < 0.6      # 什么都没解析出来
    assert guardrail.parse_confidence({"round": 3, "cells": 84, "clues": [{"text": "x"}]}) == 1.0
    assert guardrail.parse_confidence({"round": 3, "cells": 84, "clues": [{"unknown": True}]}) < 0.9


def test_resolve_bank_prefers_explicit_and_names_its_source():
    """「银行」的取值必须能说清来源，否则日志里分不清 R2 是真拦过还是拿到 0 空转。"""
    assert guardrail.resolve_bank({"bank": 5_000_000, "balance": 1_000_000}) == (5_000_000.0, "bank")
    assert guardrail.resolve_bank({"balance": "1500000"}) == (1_500_000.0, "balance")
    assert guardrail.resolve_bank({}, last_balance=800_000) == (800_000.0, "last_balance")
    assert guardrail.resolve_bank({"bank": 0, "balance": -5}, last_balance=None) == (0.0, "none")
    assert guardrail.resolve_bank(None, last_balance="bad") == (0.0, "none")


def test_r2_uses_resolved_bank_end_to_end(dist):
    """端到端：payload 只给余额时，R2 也必须真的按余额拦。"""
    bid = int(dist.quantiles["P25"]) + 1_000_000
    bank, src = guardrail.resolve_bank({"balance": 10_000_000})
    assert src == "balance"
    v = guardrail.check(bid=bid, dist=dist, max_loss_ratio=0.05, bank=bank)
    assert not v.allowed and any(r.startswith("R2_max_loss_") for r in v.reasons)


def test_r5_blocks_when_known_floor_is_below_bid(dist):
    """R5 的方向：可证明的下界都不够高时拒绝。

    离线回放的结论是"按分布出价、按实值出价的对手在场时，赢下来的永远是实值偏低的那侧"，
    所以闸门要问的不是"期望是否为正"，而是"**最低**值是否已经高于出价"。
    """
    bid = int(dist.quantiles["P50"])
    v = guardrail.check(bid=bid, dist=dist, value_floor_margin=0.10)
    assert not v.allowed and any(r.startswith("R5_floor_") for r in v.reasons)
    assert v.detail["floor"] > 0


def test_r5_passes_when_floor_clears_the_margin(dist):
    """反向对照：出价压到下界的 80% 时，R5 必须放行（否则它只是在拦一切）。"""
    floor = guardrail.known_floor(dist)
    assert floor > 0
    bid = int(round(floor * 0.80))
    v = guardrail.check(bid=bid, dist=dist, value_floor_margin=0.10)
    assert not any(r.startswith("R5_floor_") for r in v.reasons)
    assert v.detail["floor"] >= bid * 1.10


def test_known_floor_prefers_tightest_interval_lower_bound():
    """多条线索都给下界时，取**最严**的那条；没有收紧区间才退回 P10。

    形状按真实的 ``Distribution`` 来：``tightened`` 是布尔，区间在 ``intervals`` 里，
    元素是 ``('q', 'S', lo, hi)``。之前按"tightened 是列表"写会直接 TypeError。
    """
    class Fake:
        quantiles = {"P10": 1_000.0}
        mean = 5_000.0
        tightened = True
        intervals = (("q", "S", 3_000.0, 4_000.0), ("c", "音像文件", 2_500.0, 9_000.0))

    assert guardrail.known_floor(Fake()) == 3_000.0

    class NoInterval:
        quantiles = {"P10": 777.0}
        mean = 1.0
        tightened = False
        intervals = ()

    assert guardrail.known_floor(NoInterval()) == 777.0

    class TightFailed:
        quantiles = {"P10": 1_000.0}
        mean = 1.0
        tightened = True       # 声称收紧过、却没有区间 → 口径不可信，按 80% 保守取
        intervals = ()

    assert guardrail.known_floor(TightFailed()) == 800.0
