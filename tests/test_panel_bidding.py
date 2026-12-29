"""线索购买与降级出价的纯函数测试。

这两个模块的决定全部落在"文本 → 坐标"和"估值 → 出价"上，所以用假 OCR 行就能
把整条判断链钉住；真机坐标只影响点击点，不影响这里的每个断言。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1]
for path in (str(PLUGIN), str(PLUGIN.parent)):
    if path not in sys.path:
        sys.path.insert(0, path)

from auction_omni import bidding, panel  # noqa: E402


class Row:
    """一条龙 OCR 行的最小替身：只保留本模块会读的四个字段。"""

    def __init__(self, text: str, x: int, y: int, w: int = 60, h: int = 24) -> None:
        self.text = text
        self.x = x
        self.y = y
        self.w = w
        self.h = h


# ---------------------------------------------------------------- panel：钱数与按钮

@pytest.mark.parametrize(
    "text, expected",
    [
        ("购买 6,000", 6000),
        ("1,234,567", 1234567),
        ("1000000", 1000000),
        ("6.5万", 65000),
        ("起拍价 1,000,000", 1000000),
        ("没有数字", None),
        ("", None),
    ],
)
def test_parse_amount(text: str, expected: int | None) -> None:
    assert panel.parse_amount(text) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("+100K", 100000),
        ("+20K", 20000),
        ("+1M", 1000000),
        ("+500,000", 500000),
        ("+2万", 20000),
        ("+", None),
        ("100K", None),
    ],
)
def test_parse_plus(text: str, expected: int | None) -> None:
    assert panel.parse_plus(text) == expected


def test_cheapest_clue_picks_lowest_price() -> None:
    rows = [
        Row("线索一", 1400, 300),
        Row("购买 8,000", 1400, 380),
        Row("线索二", 1400, 460),
        Row("购买 5,000", 1400, 540),
        Row("线索三", 1400, 620),
        Row("购买 12,000", 1400, 700),
    ]
    card = panel.cheapest_clue(rows)
    assert card is not None
    assert card["price"] == 5000
    # 点击点是「购买」行中心，不是卡片标题
    assert card["point"][1] < 560 and card["point"][1] > 530


def test_cheapest_clue_skips_unpriced_cards() -> None:
    """价格读不到的卡不参与比价：宁可这一回合不买，也不猜。"""
    rows = [Row("购买", 1400, 380), Row("购买 7,000", 1400, 540)]
    card = panel.cheapest_clue(rows)
    assert card is not None and card["price"] == 7000
    assert panel.cheapest_clue([Row("购买", 1400, 380)]) is None


def test_confirm_bid_button_takes_bottom_most() -> None:
    rows = [
        Row("确认", 900, 200),
        Row("最低出价", 800, 940),
        Row("确认出价", 1000, 940),
    ]
    btn = panel.confirm_bid_button(rows)
    assert btn is not None
    assert btn.text == "确认出价"
    assert btn.point == (1000 + 30, 940 + 12)
    assert panel.min_bid_button(rows).text == "最低出价"


def test_plus_buttons_sorted_ascending() -> None:
    rows = [Row("+1M", 1100, 940), Row("+20K", 900, 940), Row("+100K", 1000, 940)]
    assert [b.text for b in panel.plus_buttons(rows)] == ["+20K", "+100K", "+1M"]


# ---------------------------------------------------------------- bidding：出价上限

def test_plan_bid_ok_uses_low_times_ratio_minus_costs() -> None:
    plan = bidding.plan_bid(low=400_000, costs=6_000, arena="public")
    assert plan.ok
    assert plan.target == int(400_000 * bidding.DEFAULT_RATIO) - 6_000


def test_plan_bid_refuses_without_valuation() -> None:
    plan = bidding.plan_bid(low=None, costs=0, arena="public")
    assert not plan.ok and plan.reason == "no_valuation"
    assert not bidding.plan_bid(low=0, costs=0, arena="public").ok


def test_plan_bid_respects_min_step() -> None:
    """出价必须比当前最高价高出至少一档，否则这一口根本发不出去。"""
    plan = bidding.plan_bid(low=300_000, costs=0, arena="public", highest=290_000)
    assert not plan.ok
    assert plan.reason.startswith("below_min_step")


def test_plan_bid_clamps_to_cap_and_balance() -> None:
    capped = bidding.plan_bid(low=10_000_000, costs=0, arena="luxury", hard_cap=500_000)
    assert capped.target == 500_000
    poor = bidding.plan_bid(low=10_000_000, costs=0, arena="luxury", balance=800_000)
    assert poor.target == 800_000


def test_should_buy_clue_thresholds() -> None:
    assert bidding.should_buy_clue(price=6_000, max_price=30_000, bought=0)
    assert not bidding.should_buy_clue(price=6_000, max_price=30_000, bought=1)
    assert not bidding.should_buy_clue(price=60_000, max_price=30_000, bought=0)
    assert not bidding.should_buy_clue(price=None, max_price=30_000, bought=0)
    assert not bidding.should_buy_clue(price=0, max_price=30_000, bought=0)
