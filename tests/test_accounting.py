"""结算对账：权威序、串局判据、余额偏差。"""
from __future__ import annotations

from auction_omni import accounting


def test_predictor_wins_per_field_and_conflicts_are_recorded():
    info = accounting.resolve_settlement(
        match_id="m1",
        predictor={"net": 100_000, "final_bid": 900_000, "won": True},
        screen={"net": 90_000, "final_bid": 900_000},
        ledger={"net": 80_000},
    )
    assert info.fields["net"] == 100_000
    assert info.sources["net"] == "predictor"
    assert info.fields["final_bid"] == 900_000
    assert info.won is True
    # net 三个来源都不一致，必须留证，而不是悄悄选一个
    assert any(c.startswith("net:") for c in info.conflicts)
    assert not any(c.startswith("final_bid:") for c in info.conflicts)


def test_missing_fields_are_absent_not_zero():
    info = accounting.resolve_settlement(match_id="m1", screen={"final_bid": 10})
    assert "net" not in info.fields
    assert info.fields["final_bid"] == 10
    assert info.won is None


def test_belongs_to_current_match():
    ok = accounting.SettlementInfo(match_id="m1")
    assert accounting.belongs_to_current_match(ok, "m1")[0] is True
    bad = accounting.SettlementInfo(match_id="m0")
    verdict, why = accounting.belongs_to_current_match(bad, "m1")
    assert verdict is False and "不一致" in why
    assert accounting.belongs_to_current_match(accounting.SettlementInfo(), "m1")[0] is None


def test_reconcile_lobby_balance_three_verdicts():
    assert accounting.reconcile_lobby_balance(1_000_000, 900_000, 100_000)["verdict"] == "ok"
    spend = accounting.reconcile_lobby_balance(1_000_000, 800_000, 100_000)
    assert spend["verdict"] == "unexpected_spend" and spend["delta"] == -100_000
    gain = accounting.reconcile_lobby_balance(1_000_000, 1_050_000, 100_000)
    assert gain["verdict"] == "unexpected_gain" and gain["delta"] == 150_000
    assert accounting.reconcile_lobby_balance(None, 1, 0)["verdict"] == "unknown"
    # 容差内不算异常
    assert accounting.reconcile_lobby_balance(1000, 1005, 0, tolerance=10)["verdict"] == "ok"


def test_format_helpers_readable():
    # 显示用四舍五入（123.45 → 123.5），不做截断：截断会系统性低估收益
    assert accounting.format_wan(1_234_500) == "123.5万"
    assert accounting.format_wan(9_000) == "9000"
    assert accounting.format_wan(None) == "-"
    text = accounting.format_profit_report(
        {"net": 120_000, "matches": 3, "wins": 2, "win_rate": 0.667,
         "detail": ["场次 upstart"], "conflicts": ["net: a=1, b=2"]}
    )
    assert "本局净收益 12.0万" in text and "胜率 0.667" in text and "对账冲突" in text

# ─── 余额兜底（真机 2026-12-29 06:41：右上角读成 05234850）─────────────────
from auction_omni.engine.onedragon_vision import OcrRow


def test_balance_from_rows_picks_top_right_long_number():
    rows = [
        OcrRow(text="得拍率", x=1150, y=40, w=90, h=30),
        OcrRow(text="33.3%", x=1150, y=70, w=90, h=30),
        OcrRow(text="234850", x=1250, y=110, w=120, h=30),
        OcrRow(text="05234850", x=1230, y=86, w=150, h=34),
    ]
    # 带前导 0、无千分位：必须能认成 5,234,850（而不是 05234850 或 234850）
    assert accounting.balance_from_rows(rows) == 5_234_850


def test_balance_from_rows_rejects_short_and_percent():
    rows = [
        OcrRow(text="33.3%", x=1150, y=70, w=90, h=30),
        OcrRow(text="未上榜", x=900, y=300, w=90, h=30),
        OcrRow(text="入场费", x=300, y=500, w=90, h=30),
    ]
    assert accounting.balance_from_rows(rows) is None


def test_balance_from_rows_accepts_thousand_separators():
    rows = [OcrRow(text="5,234,850", x=1200, y=80, w=160, h=30)]
    assert accounting.balance_from_rows(rows) == 5_234_850


def test_balance_from_rows_prefers_higher_row_over_far_right():
    """位置权重：先比 y（越靠上越像右上角余额），再比 x。"""
    rows = [
        OcrRow(text="999999999"[:9], x=1900, y=900, w=120, h=30),
        OcrRow(text="1500000", x=1200, y=80, w=150, h=30),
    ]
    assert accounting.balance_from_rows(rows) == 1_500_000
