"""结果查看：把账本变成能看懂的三样东西（文本 / HTML / JSON）。

设计取舍：没有做独立前台或常驻 web 服务。
理由：一条龙的所有交互都在游戏内完成，多一个端口就多一个要鉴权、要保活、
要在镜像里开防火墙的服务，而收益看板的真实需求只是"跑完一眼看见赚没赚"。
所以这里只产出：

* ``render_text``  —— 进度日志与本轮收尾时贴出来；
* ``render_html``  —— 写进插件数据目录的单文件看板（内联 CSS，无外链、无脚本）；
* ``build_dashboard`` —— 原始字典，供 OneDragon 的通知/记录系统直接取用。

单位时间收益是这里的核心指标：只看总收益无法比较"跑 2 小时"和"跑 8 小时"，
所以既有 ``coins_per_hour``，也有 ``seconds_per_match``（操作成本代理）。
"""
from __future__ import annotations

import html
import statistics
from typing import Any, Iterable, Optional, Sequence

from .engine.models import MatchRecord


def _records(recs: Optional[Sequence[Any]]) -> list[MatchRecord]:
    out: list[MatchRecord] = []
    for r in recs or ():
        out.append(r if isinstance(r, MatchRecord) else MatchRecord(**r))
    return out


def build_dashboard(
    summary: dict[str, Any],
    records: Optional[Iterable[Any]] = None,
    *,
    started_at: Optional[float] = None,
    ended_at: Optional[float] = None,
) -> dict[str, Any]:
    """把 ``Ledger.summary()`` 与逐局记录合成一张看板。

    ``started_at/ended_at`` 可显式传入（推荐：用实际挂机窗口，而不是首末局时间，
    否则"挂机 3 小时只成交 2 局"会被算成每小时收益翻倍）。
    """
    recs = _records(records)
    stamps = [getattr(r, "ts", 0.0) or 0.0 for r in recs if getattr(r, "ts", 0.0)]
    span_start = started_at or (min(stamps) if stamps else 0.0)
    span_end = ended_at or (max(stamps) if stamps else 0.0)
    span = max(0.0, (span_end - span_start))
    if span == 0 and recs:
        span = float(sum(r.duration for r in recs))
    hours = span / 3600.0 if span > 0 else 0.0

    total_net = int(summary.get("total_net", 0) or 0)
    matches = int(summary.get("matches", len(recs)) or 0)
    coins_per_hour = round(total_net / hours, 1) if hours > 0 else None
    matches_per_hour = round(matches / hours, 2) if hours > 0 else None
    seconds_per_match = round(span / matches, 1) if matches > 0 and span > 0 else None

    by_arena: dict[str, dict[str, Any]] = {}
    for venue, row in (summary.get("by_venue") or {}).items():
        vrecs = [r for r in recs if r.venue == venue]
        v_span = span
        if vrecs:
            vs = [getattr(r, "ts", 0.0) or 0.0 for r in vrecs if getattr(r, "ts", 0.0)]
            if len(vs) >= 2 and max(vs) > min(vs):
                v_span = max(vs) - min(vs)
        v_hours = v_span / 3600.0 if v_span > 0 else 0.0
        v_net = int(row.get("total_net", 0) or 0)
        by_arena[venue] = {
            "matches": row.get("matches", 0),
            "win_rate": row.get("win_rate", 0.0),
            "total_net": v_net,
            "coins_per_hour": round(v_net / v_hours, 1) if v_hours > 0 else None,
            "avg_duration": row.get("avg_duration", 0.0),
        }

    calib: dict[str, Any] = {"samples": 0, "mae": None, "p50_hit_rate": None}
    pairs = [r for r in recs if r.predicted_p50 is not None and r.box_value > 0]
    if pairs:
        calib["samples"] = len(pairs)
        calib["mae"] = round(statistics.mean([abs(r.box_value - float(r.predicted_p50)) for r in pairs]), 1)
        inside = [
            r for r in pairs
            if r.predicted_p10 is not None and r.predicted_p90 is not None
            and float(r.predicted_p10) <= r.box_value <= float(r.predicted_p90)
        ]
        calib["p50_hit_rate"] = round(len(inside) / len(pairs), 3)

    return {
        "generated_at": span_end or 0,
        "window": {"start": span_start, "end": span_end, "hours": round(hours, 3)},
        "totals": {
            "matches": matches,
            "total_net": total_net,
            "avg_net": summary.get("avg_net", 0.0),
            "win_rate": summary.get("win_rate", 0.0),
            "profit_factor": summary.get("profit_factor"),
            "max_drawdown": summary.get("max_drawdown", 0),
        },
        "efficiency": {
            "coins_per_hour": coins_per_hour,
            "matches_per_hour": matches_per_hour,
            "seconds_per_match": seconds_per_match,
            "total_clue_spend": summary.get("total_clue_spend", 0),
            "total_entry_fee": summary.get("total_entry_fee", 0),
        },
        "by_arena": by_arena,
        "calibration": calib,
        "cumulative": summary.get("cumulative", []),
        "notes": [] if recs else ["尚无已完成回合：看板指标为空是数据不足，不是算错"],
    }


def _fmt_money(v: Any) -> str:
    if v is None:
        return "-"
    try:
        return f"{int(v):,}"
    except (TypeError, ValueError):
        return str(v)


def render_text(dash: dict[str, Any], *, width: int = 46) -> str:
    """窄版文本报告，直接进日志/通知（不依赖任何第三方表格库）。"""
    t = dash.get("totals", {})
    e = dash.get("efficiency", {})
    w = dash.get("window", {})
    lines: list[str] = []
    title = "收益看板"
    lines.append(title.center(width, "-"))
    lines.append(f"回合        {t.get('matches', 0)}    胜率 {t.get('win_rate', 0)}")
    lines.append(f"净收益      {_fmt_money(t.get('total_net'))}    均 {_fmt_money(t.get('avg_net'))}")
    lines.append(f"时间窗口    {w.get('hours', 0)} 小时")
    lines.append(f"单位收益    {_fmt_money(e.get('coins_per_hour'))} / 小时")
    lines.append(f"操作成本    {e.get('seconds_per_match') or '-'} 秒/局   {e.get('matches_per_hour') or '-'} 局/小时")
    lines.append(f"手续费      {_fmt_money(e.get('total_entry_fee'))}   线索 {_fmt_money(e.get('total_clue_spend'))}")
    lines.append(f"回撤/盈亏比 {_fmt_money(t.get('max_drawdown'))} / {t.get('profit_factor')}")
    if dash.get("by_arena"):
        lines.append("".ljust(width, "-"))
        for venue, row in sorted(dash["by_arena"].items()):
            lines.append(
                f"{venue:<8} 局{row.get('matches', 0):<3} 胜率{row.get('win_rate', 0):<6} "
                f"净{_fmt_money(row.get('total_net')):<9} {_fmt_money(row.get('coins_per_hour'))}/h"
            )
    calib = dash.get("calibration") or {}
    if calib.get("samples"):
        lines.append("".ljust(width, "-"))
        lines.append(f"估值校准   样本 {calib['samples']}  MAE {calib['mae']}  区间命中 {calib['p50_hit_rate']}")
    for note in dash.get("notes") or []:
        lines.append(f"! {note}")
    return "\n".join(lines)


def render_html(dash: dict[str, Any], *, title: str = "ZZZ 拍卖收益看板") -> str:
    """单文件看板：内联样式、无脚本、无外链（可离线打开，也不引入 CDN 依赖）。"""
    t = dash.get("totals", {})
    e = dash.get("efficiency", {})
    w = dash.get("window", {})
    rows = "".join(
        "<tr><th>{}</th><td>{}</td></tr>".format(html.escape(k), html.escape(str(v)))
        for k, v in [
            ("回合数", t.get("matches", 0)),
            ("胜率", t.get("win_rate", 0)),
            ("净收益", _fmt_money(t.get("total_net"))),
            ("平均每局", _fmt_money(t.get("avg_net"))),
            ("挂机时长（小时）", w.get("hours", 0)),
            ("单位收益（每小时）", _fmt_money(e.get("coins_per_hour"))),
            ("秒 / 局", e.get("seconds_per_match") or "-"),
            ("局 / 小时", e.get("matches_per_hour") or "-"),
            ("最大回撤", _fmt_money(t.get("max_drawdown"))),
            ("盈亏比", t.get("profit_factor")),
        ]
    )
    arena_rows = "".join(
        "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
            html.escape(venue),
            row.get("matches", 0),
            row.get("win_rate", 0),
            _fmt_money(row.get("total_net")),
            _fmt_money(row.get("coins_per_hour")),
        )
        for venue, row in sorted((dash.get("by_arena") or {}).items())
    ) or "<tr><td colspan='5'>暂无数据</td></tr>"

    calib = dash.get("calibration") or {}
    calib_txt = (
        f"样本 {calib.get('samples')} · MAE {calib.get('mae')} · 区间命中 {calib.get('p50_hit_rate')}"
        if calib.get("samples") else "暂无校准样本"
    )
    notes = "".join(f"<li>{html.escape(n)}</li>" for n in (dash.get("notes") or []))
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title>
<style>
:root{{color-scheme:dark}}
body{{margin:0;padding:24px;background:#12141a;color:#e6e8ee;font:14px/1.6 -apple-system,Segoe UI,Microsoft YaHei,sans-serif}}
h1{{font-size:18px;margin:0 0 16px}}
h2{{font-size:14px;margin:24px 0 8px;color:#9aa4b2}}
table{{border-collapse:collapse;width:100%;max-width:720px}}
th,td{{padding:6px 10px;border-bottom:1px solid #232733;text-align:left}}
th{{color:#9aa4b2;font-weight:500;width:40%}}
tfoot{{color:#9aa4b2}}
.muted{{color:#77808f;font-size:12px}}
</style></head>
<body>
<h1>{html.escape(title)}</h1>
<table>{rows}</table>
<h2>分场次</h2>
<table><thead><tr><th>场次</th><th>局数</th><th>胜率</th><th>净收益</th><th>每小时</th></tr></thead>
<tbody>{arena_rows}</tbody></table>
<h2>估值校准</h2>
<p>{html.escape(calib_txt)}</p>
<ul>{notes}</ul>
<p class="muted">由 zzz-auction-omni 生成；数据来自本机账本，不含外链资源。</p>
</body></html>
"""


def write_dashboard(path: Any, dash: dict[str, Any], *, fmt: str = "html") -> None:
    """落盘看板。``fmt='html'`` 写单文件页面，``'txt'`` 写窄版文本。"""
    import json
    from pathlib import Path

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "html":
        target.write_text(render_html(dash), encoding="utf-8")
    elif fmt == "json":
        target.write_text(json.dumps(dash, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        target.write_text(render_text(dash), encoding="utf-8")


__all__ = ["build_dashboard", "render_text", "render_html", "write_dashboard"]
