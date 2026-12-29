"""逐局复盘：从 events.jsonl 还原「一局 = 一场比赛」的完整账本。

只读事件流，不改插件运行状态，因此对局中随时可跑：

    python -m auction_omni.match_review --limit 3
    python -m auction_omni.match_review --write      # 写 plugin_data/matches/<id>.md

设计约定（与 app.py 的记账口径一致）:
- 一局以 ``match_open`` 起头，下一局的 ``match_open`` 或文件结束为界；
- 线索花费只认 ``degraded_clue`` 里 ``clicked=true`` 的记录（真的花出去的钱）；
- 最终出价只认 ``bid_attempt``（点击成功的意图）；
- 结算真值优先 ``settlement_parsed``，其次 ``settlement``，最后用
  ``settlement_animating`` 的最后一次指纹做「未定稿」提示。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass
class MatchReview:
    match_id: str = ""
    started: str = ""
    capital: Optional[int] = None
    rounds: int = 0
    clue_buys: List[Dict[str, Any]] = field(default_factory=list)
    bids: List[Dict[str, Any]] = field(default_factory=list)
    attempted: Optional[Dict[str, Any]] = None
    settle: Optional[Dict[str, Any]] = None
    animating: str = ""
    our_net: Optional[int] = None
    ended: str = ""

    @property
    def clue_spend(self) -> int:
        return sum(int(c.get("price") or 0) for c in self.clue_buys)

    @property
    def bid_spend(self) -> int:
        if self.attempted:
            return int(self.attempted.get("bid_spend") or 0)
        return 0

    @property
    def settled(self) -> bool:
        """只有 `settlement_parsed`（面板三数）才算定稿；`settlement` 摘要是余额差算的。"""

        return bool(self.settle) and self.settle.get("source") == "parsed"


def _obj(line: str) -> Optional[Dict[str, Any]]:
    line = line.strip()
    if not line:
        return None
    try:
        data = json.loads(line)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def parse_events(lines: List[str]) -> List[MatchReview]:
    """按 match_open 切分事件流，返回按时间排序的逐局账本。"""

    matches: List[MatchReview] = []
    cur: Optional[MatchReview] = None

    for line in lines:
        ev = _obj(line)
        if not ev:
            continue
        kind = ev.get("kind")
        ts = str(ev.get("ts") or "")
        if kind == "match_open":
            cur = MatchReview(match_id=str(ev.get("match_id") or ""), started=ts)
            matches.append(cur)
            continue
        if cur is None:
            continue
        cur.ended = ts
        if kind == "phase":
            rnd = int(ev.get("round_num") or 0)
            if rnd > cur.rounds:
                cur.rounds = rnd
            if cur.capital is None and ev.get("balance") is not None:
                cur.capital = int(ev.get("balance"))
        elif kind == "degraded_clue":
            if ev.get("clicked"):
                cur.clue_buys.append(
                    {"ts": ts, "price": int(ev.get("price") or 0), "score": ev.get("score")}
                )
        elif kind == "degraded_bid":
            cur.bids.append(
                {
                    "ts": ts,
                    "target": ev.get("target"),
                    "low": ev.get("low"),
                    "ratio": ev.get("ratio"),
                    "cells": ev.get("cells"),
                    "highest": ev.get("highest"),
                    "reason": ev.get("reason"),
                }
            )
        elif kind == "bid_attempt":
            if ev.get("clicked"):
                cur.attempted = dict(ev)
        elif kind == "settlement_animating":
            cur.animating = str(ev.get("signature") or "")
        elif kind == "settlement_parsed":
            cur.settle = {
                "source": "parsed",
                "won": ev.get("won"),
                "box_value": ev.get("box_value"),
                "winner_spend": ev.get("winner_spend"),
                "winner_net": ev.get("winner_net"),
            }
        elif kind == "settlement":
            if cur.settle is None:
                cur.settle = {
                    "source": "summary",
                    "won": ev.get("won"),
                    "box_value": None,
                    "winner_spend": ev.get("bid_spend"),
                    "winner_net": None,
                }
            net = ev.get("net")
            if net is not None:
                cur.our_net = int(net)
    return matches


def verdict(m: MatchReview) -> str:
    """只做算术判读，不猜游戏语义。"""

    if not m.settled:
        return "结算未定稿（动画未停或未进结算页）"
    s = m.settle or {}
    box = s.get("box_value")
    spend = s.get("winner_spend")
    if m.attempted:
        our = int(m.attempted.get("target") or 0)
        won = s.get("won")
        if won is True:
            if isinstance(box, int) and box >= our:
                return f"赢下且赚钱：箱值 {box:,} ≥ 出价 {our:,}"
            if isinstance(box, int):
                return f"赢下但亏：箱值 {box:,} < 出价 {our:,}"
            return "赢下，箱值未读到"
        if isinstance(box, int) and box < our:
            return f"没赢反而避险：箱值 {box:,} < 我方出价 {our:,}"
        return f"没赢：我方 {our:,} 低于成交 {spend or '?'}"
    if isinstance(box, int):
        return f"未出价：箱值 {box:,}，成交 {spend if spend is not None else '?'}"
    return "未出价，结算未读到箱值"


def render(m: MatchReview, index: int = 1) -> str:
    lines = [f"### 第 {index} 局 {m.match_id} · {m.started}"]
    lines.append("")
    lines.append("| 项 | 值 |")
    lines.append("|---|---|")
    lines.append(f"| 回合数 | {m.rounds or '?'} |")
    if m.capital is not None:
        lines.append(f"| 开局本金 | {m.capital:,} |")
    if m.clue_buys:
        detail = " / ".join(
            f"@{int(c['price']):,}({c.get('score') if c.get('score') is not None else '?'})"
            for c in m.clue_buys
        )
        lines.append(f"| 线索 | {detail} = {m.clue_spend:,} |")
    else:
        lines.append("| 线索 | 未购买 |")
    if m.bids:
        last = m.bids[-1]
        lines.append(
            f"| 估值/封顶 | 下沿 {last.get('low')} · 比例 {last.get('ratio')} · 格子 {last.get('cells')} |"
        )
    if m.attempted:
        lines.append(f"| 最终出价 | {int(m.attempted.get('target') or 0):,} |")
    else:
        lines.append("| 最终出价 | 未出价 |")
    if m.settled:
        s = m.settle or {}
        box = s.get("box_value")
        box_s = f"{box:,}" if isinstance(box, int) else "未读到"
        spend = s.get("winner_spend")
        spend_s = f"{spend:,}" if isinstance(spend, int) else "未读到"
        wnet = s.get("winner_net")
        wnet_s = f"{wnet:,}" if isinstance(wnet, int) else "未读到"
        lines.append(f"| 结算 | 箱值 {box_s} · 获拍者花费 {spend_s} · 获拍者收益 {wnet_s} |")
    elif m.settle:
        lines.append("| 结算 | 只有余额差摘要，面板三数未读到（不算真值） |")
    elif m.animating:
        lines.append(f"| 结算 | 动画未停：{m.animating} |")
    else:
        lines.append("| 结算 | 未进入结算页 |")
    if m.our_net is not None:
        lines.append(f"| 我方净收益 | {m.our_net:,} |")
    lines.append(f"| 判读 | {verdict(m)} |")
    lines.append("")
    return "\n".join(lines)


def review_text(matches: List[MatchReview]) -> str:
    if not matches:
        return "没有可复盘的比赛（events.jsonl 里没有 match_open）。"
    return "\n".join(render(m, i + 1) for i, m in enumerate(matches))


def to_record(m: MatchReview) -> Dict[str, Any]:
    return {
        "match_id": m.match_id,
        "started": m.started,
        "ended": m.ended,
        "rounds": m.rounds,
        "capital": m.capital,
        "clue_buys": m.clue_buys,
        "clue_spend": m.clue_spend,
        "bids": m.bids,
        "attempted": m.attempted,
        "settle": m.settle,
        "animating": m.animating,
        "our_net": m.our_net,
        "verdict": verdict(m),
        "settled": m.settled,
    }
