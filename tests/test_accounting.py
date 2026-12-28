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
