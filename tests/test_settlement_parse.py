"""结算面板解析与终拍阶段兜底：读不到就是 None，不拿 0 冒充。

真机样本（2026-12-29 19:51，BID LOST 页）：
    获拍者 limbo / 盲盒价值 3,900 / 获拍者花费 223,600 / 获拍者收益 -219,200
"""
from __future__ import annotations

from types import SimpleNamespace as Row

from auction_omni import accounting
from auction_omni import board


def test_settlement_signature_tracks_the_animation() -> None:
    """盲盒价值是一点一点跳出来的：指纹变了就说明还没停住。

    真机 20:23 一局：1,350 → 2,500 → 284,100（最终）。读早了拿到的是中间值，
    上一版账本里的 243 / 2,500 都是这么来的。
    """
    early = _rows("盲盒价值", "1,350", "获拍者花费", "231,800")
    mid = _rows("盲盒价值", "2,500", "获拍者花费", "231,800")
    final = _rows("盲盒价值", "284,100", "获拍者花费", "231,800")
    assert accounting.settlement_signature(early) != accounting.settlement_signature(mid)
    assert accounting.settlement_signature(mid) != accounting.settlement_signature(final)
    # 同一读数重复出现 → 指纹相同（这就是"停住了"的判据）
    assert accounting.settlement_signature(final) == accounting.settlement_signature(
        _rows("盲盒价值", "284,100", "获拍者花费", "231,800")
    )
    # 最终面板的真值：284,100 − 231,800 = +52,300（对手微弱盈利）
    assert accounting.parse_settlement_rows(final)["box_value"] == 284100
    assert accounting.parse_settlement_rows(final)["winner_spend"] == 231800


def _rows(*texts: str) -> list[Row]:
    return [Row(text=text) for text in texts]


def test_bid_lost_panel_parses_same_line_values():
    parsed = accounting.parse_settlement_rows(_rows(
        "BID LOST", "获拍者 limbo", "盲盒价值 3,900",
        "获拍者花费 223,600", "获拍者收益 -219,200", "2P", "3P",
    ))
    assert parsed["won"] is False
    assert parsed["box_value"] == 3_900
    assert parsed["winner_spend"] == 223_600
    assert parsed["winner_net"] == -219_200


def test_label_and_value_on_separate_rows():
    parsed = accounting.parse_settlement_rows(_rows(
        "获拍者收益", "-219,200", "盲盒价值", "3,900",
    ))
    assert parsed["winner_net"] == -219_200
    # 盲盒价值的下一行是 3,900 → 允许跳过空行取值
    assert parsed["box_value"] == 3_900


def test_bid_win_and_missing_rows():
    won = accounting.parse_settlement_rows(_rows("BID WIN", "盲盒价值 1,200,000"))
    assert won["won"] is True
    assert won["box_value"] == 1_200_000
    # 没有的字段一律 None：0 会被下游当成"读到了 0"
    assert won["winner_net"] is None
    assert won["winner_spend"] is None

    empty = accounting.parse_settlement_rows([])
    assert empty["won"] is None
    assert empty["box_value"] is None
    assert accounting.parse_settlement_rows(None)["winner_net"] is None


def test_override_phase_upgrades_only_forward():
    phase, why = board.override_phase("CLUE_BUY", ["最终出价", "01:00"])
    assert phase == "FINAL_BID"
    assert why == "screen:最终出价"

    assert board.override_phase("FINAL_BID", []) == ("FINAL_BID", "")
    assert board.override_phase("SETTLEMENT", ["所有C级藏品价值为?"]) == ("SETTLEMENT", "")
