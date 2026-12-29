"""参考估值区间解析：整箱口径的唯一来源。

真机 2026-12-29 16:46 的依据：自己的 valuation 只看得到已翻开的 4~5 格，
线性外推得 low=900，而游戏给的参考估值下沿是 11,250 —— 出价 255 永远不成交。
所以「能不能读到整箱区间」是能不能出对的价的前置条件，必须单测。
"""

from __future__ import annotations

from types import SimpleNamespace

from auction_omni import panel


def _row(text: str, x: int = 0, y: int = 0) -> SimpleNamespace:
    return SimpleNamespace(text=text, x=x, y=y, w=len(text) * 12, h=20)


def test_range_read_from_single_row():
    rows = [_row("参考估值"), _row("11,250 ~ 65,700", 700, 220)]
    assert panel.parse_reference_estimate(rows) == (11250, 65700)


def test_range_read_when_split_across_rows():
    rows = [_row("参考估值"), _row("54,750"), _row("~218,250")]
    assert panel.parse_reference_estimate(rows) == (54750, 218250)


def test_absent_range_returns_none():
    assert panel.parse_reference_estimate([_row("第1回合"), _row("已有线索")]) is None


def test_reversed_or_zero_range_rejected():
    assert panel.parse_reference_estimate([_row("65,700 ~ 11,250")]) is None
    assert panel.parse_reference_estimate([_row("0 ~ 65,700")]) is None
