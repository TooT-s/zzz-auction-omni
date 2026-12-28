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
