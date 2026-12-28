"""结果看板：单位时间收益、分场次、估值校准、空数据不谎报。"""
from __future__ import annotations

from auction_omni import viewer
from auction_omni.engine.models import MatchRecord


def _rec(ts: float, net: int, venue: str = "upstart", **kw) -> MatchRecord:
    return MatchRecord(match_id=f"m{ts}", venue=venue, strategy="smart", risk="balanced",
                       net=net, duration=kw.pop("duration", 300.0), ts=ts, **kw)


def test_dashboard_computes_coins_per_hour_from_window():
    recs = [_rec(1000.0, 100_000), _rec(4600.0, 200_000)]
    summary = {
        "matches": 2, "total_net": 300_000, "avg_net": 150_000.0, "win_rate": 1.0,
        "profit_factor": None, "max_drawdown": 0, "cumulative": [100_000, 300_000],
        "by_venue": {"upstart": {"matches": 2, "win_rate": 1.0, "total_net": 300_000, "avg_duration": 300.0}},
    }
    dash = viewer.build_dashboard(summary, recs, started_at=1000.0, ended_at=4600.0)
    assert dash["window"]["hours"] == 1.0
    assert dash["efficiency"]["coins_per_hour"] == 300_000.0
    assert dash["efficiency"]["seconds_per_match"] == 1800.0
    assert dash["by_arena"]["upstart"]["coins_per_hour"] == 300_000.0


def test_dashboard_without_records_says_so_instead_of_faking_zero():
    dash = viewer.build_dashboard({"matches": 0, "total_net": 0}, [])
    assert dash["efficiency"]["coins_per_hour"] is None
    assert dash["efficiency"]["seconds_per_match"] is None
    assert any("尚无已完成回合" in n for n in dash["notes"])


def test_calibration_reports_mae_and_interval_hit_rate():
    recs = [
        _rec(1000.0, 0, box_value=100_000, predicted_p50=120_000.0, predicted_p10=80_000.0, predicted_p90=160_000.0),
        _rec(2000.0, 0, box_value=300_000, predicted_p50=250_000.0, predicted_p10=100_000.0, predicted_p90=200_000.0),
    ]
    dash = viewer.build_dashboard({"matches": 2, "total_net": 0}, recs, started_at=1000.0, ended_at=2000.0)
    calib = dash["calibration"]
    assert calib["samples"] == 2
    assert calib["mae"] == 35_000.0            # (20000 + 50000) / 2
    assert calib["p50_hit_rate"] == 0.5        # 第 2 局 300k 落在 [100k,200k] 之外


def test_render_text_and_html_contain_core_metrics():
    recs = [_rec(1000.0, 50_000)]
    dash = viewer.build_dashboard({"matches": 1, "total_net": 50_000, "win_rate": 1.0,
                                   "by_venue": {"upstart": {"matches": 1, "win_rate": 1.0,
                                                            "total_net": 50_000, "avg_duration": 300.0}}},
                                  recs, started_at=1000.0, ended_at=4600.0)
    text = viewer.render_text(dash)
    assert "单位收益" in text and "upstart" in text
    page = viewer.render_html(dash, title="我的看板")
    assert "我的看板" in page and "<script" not in page and "http" not in page.split("<style")[0]


def test_render_html_escapes_injected_text():
    dash = viewer.build_dashboard({"matches": 0, "total_net": 0}, [])
    dash["notes"] = ["<img src=x onerror=alert(1)>"]
    page = viewer.render_html(dash)
    assert "<img src=x" not in page
    assert "&lt;img" in page
