"""线索支出判据：信息价值不能全额变现（0.65）、同质线索覆盖折减（0.05）。"""
from __future__ import annotations

from auction_omni.engine.clues import (
    HOMOGENEOUS_COVER_FACTOR,
    INFO_REALIZE_RATIO,
    ClueAdvisor,
    ClueContext,
    parse_clue,
)
from auction_omni.engine.config import OmniConfig
from auction_omni.engine.models import ClueCard

# 解析器认的是「所有/整箱 藏品 + 总价值为 N」这一族措辞（engine/clues.py:22-40）
TOTAL_TEXT = "所有藏品的总价值为8000000"


def _cfg(**kw) -> OmniConfig:
    base = OmniConfig()
    base.clue_price_per_score = 6000.0
    base.buy_min_score_early = 3.0
    base.buy_min_score_late = 4.0
    base.max_clue_buy_cost = 0
    base.max_match_clue_spend = 0
    for key, value in kw.items():
        setattr(base, key, value)
    return base


def _card(text: str, price: int, slot: int = 1) -> ClueCard:
    return ClueCard(slot=slot, text=text, price=price)


def test_parse_clue_recognises_total_value_kind():
    """上游判据依赖 kind，先钉住解析结果，避免折减被"认不出→eff=0"伪装通过。"""
    clue = parse_clue(TOTAL_TEXT)
    assert clue.kind == "total_value", clue
    assert clue.value == 8_000_000


def test_cap_is_discounted_by_realize_ratio():
    """整箱总价值线索：eff 再大也不付全额，上限要乘 0.65。"""
    advisor = ClueAdvisor()
    ctx = ClueContext(round_num=1, balance=50_000_000)
    clue, base, eff, notes = advisor.score_card(_card(TOTAL_TEXT, 0), ctx, _cfg())
    assert eff > 0, notes

    pps = 6000.0
    full = int(eff * pps)
    discounted = int(eff * pps * INFO_REALIZE_RATIO)
    assert discounted < full

    # 落在"全额上限"与"折后上限"之间：折后口径必须拒绝
    mid = (discounted + full) // 2
    dec = advisor.decide_buy(_card(TOTAL_TEXT, mid), ctx, _cfg())
    assert dec.action == "skip", dec.reason
    assert "上限" in dec.reason

    # 明显低于折后上限：必须买
    cheap = max(1, discounted // 2)
    dec2 = advisor.decide_buy(_card(TOTAL_TEXT, cheap), ctx, _cfg())
    assert dec2.action == "buy", dec2.reason


def test_homogeneous_clue_second_purchase_loses_most_value():
    advisor = ClueAdvisor()
    price = 1200
    cfg = _cfg()
    ctx = ClueContext(round_num=1, balance=50_000_000)

    first = advisor.decide_buy(_card(TOTAL_TEXT, price), ctx, cfg)
    assert first.action == "buy", first.reason

    kind = parse_clue(TOTAL_TEXT).kind
    second = advisor.decide_buy(
        _card(TOTAL_TEXT, price), ClueContext(round_num=1, balance=50_000_000,
                                             bought_kinds=(kind,)), cfg)
    assert second.action == "skip"
    # 折减必须作用在效用/上限上，而不是被余额或次数挡住
    assert second.utility < first.utility
    assert second.cap is not None and first.cap is not None and second.cap <= first.cap
    assert HOMOGENEOUS_COVER_FACTOR < 0.1
