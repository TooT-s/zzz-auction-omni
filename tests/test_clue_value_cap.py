"""线索价值上限（0.65 变现比例 + 同 kind 0.05）落进实机选卡路径。"""
from __future__ import annotations

import auction_omni.clues as clues


def _card(text: str, price: int, score: int = 100) -> dict:
    return {"text": text, "price": price, "score": score, "point": (10, 20), "state": "available"}


def test_clue_kind_is_resolved_for_supported_wording():
    kind = clues.clue_kind("所有藏品的总价值为8000000")
    assert kind, "解析不出 kind 时同 kind 折减永远不会触发"


def test_value_cap_matches_ratio_and_same_kind_factor():
    base = clues.clue_value_cap(100, 6000)
    same = clues.clue_value_cap(100, 6000, same_kind=True)
    assert base == int(100 * 6000 * clues.INFO_REALIZE_RATIO)
    assert same == int(100 * 6000 * clues.INFO_REALIZE_RATIO * clues.SAME_KIND_FACTOR)
    assert same < base


def test_pick_clue_rejects_price_above_value_cap():
    text = "所有藏品的总价值为8000000"
    cap = clues.clue_value_cap(100, 6000)
    # 价格上限放到极大，只为单独验证"价值上限"这条闸门
    assert clues.pick_clue([_card(text, cap + 1)], 10**9, price_per_score=6000) is None
    picked = clues.pick_clue([_card(text, cap)], 10**9, price_per_score=6000)
    assert picked is not None
    assert picked["value_cap"] == cap


def test_pick_clue_discounts_same_kind_on_second_purchase():
    text = "所有藏品的总价值为8000000"
    kind = clues.clue_kind(text)
    assert kind
    cap_first = clues.clue_value_cap(100, 6000)
    cap_second = clues.clue_value_cap(100, 6000, same_kind=True)

    # 价落在"首张愿意付"与"第二张愿意付"之间：首张买、第二张不买
    price = (cap_second + cap_first) // 2
    assert clues.pick_clue([_card(text, price)], 10**9, price_per_score=6000) is not None
    assert clues.pick_clue([_card(text, price)], 10**9, price_per_score=6000,
                           bought_kinds=[kind]) is None


def test_pick_clue_without_price_per_score_keeps_old_behaviour():
    text = "所有藏品的总价值为8000000"
    picked = clues.pick_clue([_card(text, 9000)], 20000)
    assert picked is not None and "value_cap" not in picked
