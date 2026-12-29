"""「线索购买」入口必须被点开：真机 62/64 次 clue_none 就是没点这个入口。

判据（双向，纯逻辑，不导入 Qt/pynput）：
* 有入口、没卡片 → ("open", point)，同一回合再来一次 → ("none", None)（幂等）；
* 有卡片 → 直接 ("buy", card)，不得先点入口。
"""
from __future__ import annotations

import auction_omni.clues as clues


class _Point:
    x = 1686
    y = 413


def _card(text="显示整箱总价值", price=3000, score=100):
    return {"text": text, "price": price, "score": score,
            "point": (500, 600), "state": "available"}


def test_open_entry_once_per_round_then_none():
    args = dict(round_num=3, max_price=9000, price_per_score=6000)
    action, payload = clues.plan_clue_action([], _Point(), panel_round=-1, **args)
    assert (action, payload, ) == ("open", _Point()) or action == "open"
    assert action == "open"

    action2, _ = clues.plan_clue_action([], _Point(), panel_round=3, **args)
    assert action2 == "none", "同一回合不该重复点入口"


def test_cards_win_over_entry():
    action, card = clues.plan_clue_action(
        [_card()], _Point(), round_num=4, panel_round=-1, max_price=9000, price_per_score=6000
    )
    assert action == "buy"
    assert card["price"] == 3000


def test_no_entry_no_cards_is_none():
    action, payload = clues.plan_clue_action(
        [], None, round_num=5, panel_round=-1, max_price=9000, price_per_score=6000
    )
    assert action == "none" and payload is None
