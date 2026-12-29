"""Clue text parsing, information scoring and buy/auction decisions.

Scoring blends LLsetnow's clue RL thresholds with LH0310's zero-gain rules:
  * information score table per clue type/quality
  * round decay + information saturation penalty
  * role bonuses: 叶瞬光 (category reveal) +20% on category clues,
                   雅 (quality reveal) +15% on quality clues
  * zero-gain rules: already-known max quality / known total value / duplicate text
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from .config import OmniConfig
from .models import CATEGORIES, QUALITIES, Clue, ClueCard, ClueDecision

_CAT_PATTERN = "(战术装备|工业物资|珠宝饰品|音像文件|收藏纪念|日用服饰|服饰日用)"
_NUM = r"(\d[\d,]*)"

_PATTERNS_SCOPED = [
    # (scope, regex, kind_prefix, extra)
    ("quality_category", re.compile(rf"所有\s*([CBASZ])\s*级\s*{_CAT_PATTERN}\s*类?\s*藏品"), "quality_category_", "qc"),
    ("quality", re.compile(r"所有\s*([CBASZ])\s*级\s*(?:藏品)?"), "quality_", "q"),
    ("category", re.compile(rf"所有\s*{_CAT_PATTERN}\s*类?\s*藏品"), "category_", "c"),
    ("cell", re.compile(r"所有\s*占?\s*(\d+)\s*格\s*(?:的)?\s*藏品"), "cell_", "n"),
    ("total", re.compile(r"(?:所有|全部|整箱|本局所有)\s*(?:的)?\s*藏品"), "total_", "t"),
]

_METRIC_PATTERNS = [
    ("max_value", re.compile(rf"最高价值\s*(?:为|是)?\s*{_NUM}\s*(万)?")),
    ("count", re.compile(rf"(?:总数量|数量)\s*(?:为|是)?\s*{_NUM}\s*件")),
    ("value", re.compile(rf"总价值\s*(?:为|是)?\s*{_NUM}\s*(万)?")),
    ("cells", re.compile(rf"(?:总占格数|占格数|总格数)\s*(?:为|是)?\s*{_NUM}\s*格?")),
    ("avg", re.compile(rf"(?:平均价值|均价)\s*(?:为|是)?\s*{_NUM}\s*(万)?")),
]


def _normalize(raw: str) -> str:
    s = str(raw or "")
    s = s.replace("，", ",").replace("：", ":").replace("？", "?").replace("　", " ")
    s = s.replace("服饰日用", "日用服饰")
    # lowercase quality letter before 级 -> uppercase (ZZZ engine only accepts uppercase)
    s = re.sub(r"(?<![A-Za-z])([cbasz])(?=\s*级)", lambda m: m.group(1).upper(), s)
    s = re.sub(r"\s+", "", s)
    return s


def _to_int(token: str, wan: Optional[str]) -> Optional[int]:
    try:
        val = int(token.replace(",", ""))
    except Exception:
        return None
    if wan:
        val *= 10_000
    return val


def _metric_after(rest: str) -> tuple[Optional[str], Optional[int]]:
    for metric, pat in _METRIC_PATTERNS:
        m = pat.search(rest)
        if m:
            if metric in ("max_value", "value", "avg"):
                v = _to_int(m.group(1), m.group(2) if m.lastindex and m.lastindex >= 2 else None)
            else:
                v = _to_int(m.group(1), None)
            if v is not None:
                return metric, v
    return None, None


def parse_clue(raw: str) -> Clue:
    text = str(raw or "")
    s = _normalize(text)
    if not s:
        return Clue(text=text, kind="unknown")

    for scope, pat, prefix, tag in _PATTERNS_SCOPED:
        m = pat.search(s)
        if not m:
            continue
        rest = s[m.end():]
        metric, value = _metric_after(rest)
        if metric is None:
            continue
        clue = Clue(text=text, kind=f"{prefix}{metric}", metric=metric, value=value, scope=scope)
        if tag in ("q", "qc"):
            clue.quality = m.group(1)
        if tag == "qc":
            clue.category = m.group(2)
        elif tag == "c":
            clue.category = m.group(1)
        elif tag == "n":
            clue.cells = int(m.group(1))
        return clue

    m = re.search(r"最高品质\s*(?:为|是)?\s*([CBASZ])", s)
    if m:
        return Clue(text=text, kind="max_quality", quality=m.group(1), metric="max_quality", scope="total")
    m = re.search(r"最高品质(?:的)?藏品\s*(?:为|是)\s*([CBASZ])", s)
    if m:
        return Clue(text=text, kind="max_quality", quality=m.group(1), metric="max_quality", scope="total")
    m = re.search(rf"最高价值(?:的)?(?:藏品)?(?:价值)?\s*(?:为|是)?\s*{_NUM}\s*(万)?", s)
    if m:
        return Clue(
            text=text, kind="max_value", metric="max_value",
            value=_to_int(m.group(1), m.group(2)), scope="total",
        )
    return Clue(text=text, kind="unknown")


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------
_BASE: dict[str, Any] = {
    "total_value": 10.0, "total_count": 7.5, "total_cells": 5.0, "total_avg": 6.0,
    "max_quality": 9.5, "max_value": 8.0,
    "quality_value": {"Z": 10.0, "S": 8.5, "A": 7.0, "B": 5.5, "C": 4.5},
    "quality_count": {"Z": 9.5, "S": 8.0, "A": 6.5, "B": 5.0, "C": 4.0},
    "quality_cells": {"Z": 8.0, "S": 6.5, "A": 5.0, "B": 3.5, "C": 2.5},
    "quality_avg": {"Z": 8.0, "S": 6.5, "A": 5.0, "B": 3.5, "C": 2.5},
    "quality_max_value": {"Z": 8.5, "S": 7.0, "A": 5.5, "B": 4.0, "C": 3.0},
    "category_value": 6.5, "category_count": 4.5, "category_cells": 3.5,
    "category_avg": 4.5, "category_max_value": 5.0,
    "cell_count": 4.0, "cell_value": 6.0, "cell_cells": 3.0, "cell_avg": 5.0, "cell_max_value": 4.5,
    "quality_category_count": 5.5, "quality_category_value": 7.5,
    "quality_category_cells": 4.5, "quality_category_avg": 6.0, "quality_category_max_value": 6.5,
}


def clue_base_score(clue: Clue) -> float:
    table = _BASE.get(clue.kind)
    if table is None:
        return 0.0
    if isinstance(table, dict):
        return float(table.get(clue.quality or "", 0.0))
    if isinstance(table, (int, float)):
        return float(table)
    return 0.0


# 信息价值 ≠ 可付价格：线索带来的"信息上界"不能全额变现（对手也在看同一批信息，
# 且买线索本身是沉没成本）。0.65 来自 wovp clue_advisor.py:51 的 _MAX_BID_RATIO。
INFO_REALIZE_RATIO = 0.65
# 同质线索的覆盖折减：同一种线索第二次买，新增信息只剩零头。
# wovp clue_advisor.py:161-172 的覆盖因子 0.05。
HOMOGENEOUS_COVER_FACTOR = 0.05


@dataclass
class ClueContext:
    round_num: int = 1
    confirmed_clues: int = 0
    agent: str = "general"
    max_quality_known: Optional[str] = None
    max_value_known: Optional[int] = None
    total_value_known: bool = False
    existing_texts: tuple[str, ...] = ()
    spent: int = 0
    balance: Optional[int] = None
    entry_fee: int = 0
    purchase_slots_left: Optional[int] = None
    bought_kinds: tuple[str, ...] = ()      # 本局已买过的线索种类（同质线索边际价值极低）


def build_clue_context(
    round_num: int,
    clues: Iterable[Clue],
    board_qualities: Iterable[Optional[str]] = (),
    agent: str = "general",
    spent: int = 0,
    balance: Optional[int] = None,
    entry_fee: int = 0,
) -> ClueContext:
    clues = list(clues)
    known_max: Optional[str] = None
    max_value_known = None
    total_value_known = False
    for c in clues:
        if c.kind == "max_quality" and c.quality:
            known_max = _higher(known_max, c.quality)
        if c.kind == "quality_count" and c.value and c.value > 0 and c.quality:
            known_max = _higher(known_max, c.quality)
        if c.kind == "quality_value" and c.value and c.value > 0 and c.quality:
            known_max = _higher(known_max, c.quality)
        if c.kind == "quality_cells" and c.value and c.value > 0 and c.quality:
            known_max = _higher(known_max, c.quality)
        if c.kind == "max_value" and c.value is not None:
            max_value_known = c.value
        if c.kind == "total_value":
            total_value_known = True
    for q in board_qualities:
        if q in QUALITIES:
            known_max = _higher(known_max, q)
    return ClueContext(
        round_num=round_num,
        confirmed_clues=len(clues),
        agent=agent,
        max_quality_known=known_max,
        max_value_known=max_value_known,
        total_value_known=total_value_known,
        existing_texts=tuple(c.text for c in clues),
        spent=spent,
        balance=balance,
        entry_fee=entry_fee,
    )


def _higher(current: Optional[str], q: Optional[str]) -> Optional[str]:
    if q not in QUALITIES:
        return current
    if current is None:
        return q
    return q if QUALITIES.index(q) > QUALITIES.index(current) else current


def score_clue(clue: Clue, ctx: ClueContext, cfg: OmniConfig) -> tuple[float, float, list[str]]:
    """Return (base_score, effective_score, notes)."""
    notes: list[str] = []
    base = clue_base_score(clue)
    if base <= 0.0:
        return 0.0, 0.0, ["未知/不支持的线索文本，记 0 分"]

    if clue.text and clue.text in ctx.existing_texts:
        return 0.0, 0.0, ["重复线索，记 0 分"]

    eff = base
    if ctx.round_num >= 2:
        factor = max(0.55, float(cfg.round_decay) ** (ctx.round_num - 2))
        eff *= factor
        notes.append(f"回合衰减×{factor:.2f}")
    if ctx.confirmed_clues > 2:
        pen = min(1.5, float(cfg.info_saturation_step) * (ctx.confirmed_clues - 2))
        eff -= pen
        notes.append(f"信息饱和-{pen:.2f}")
    if ctx.agent == "yeshunguang" and clue.category:
        eff *= 1.2
        notes.append("叶瞬光·品类揭示×1.2")
    if ctx.agent == "miyabi" and clue.quality:
        eff *= 1.15
        notes.append("雅·逐级揭示×1.15")

    # zero-gain rules (LH0310)
    if clue.kind == "max_quality" and ctx.max_quality_known is not None:
        return base, 0.0, notes + [f"最高品质已知({ctx.max_quality_known})，最高品质卡零增益"]
    if ctx.total_value_known and clue.kind != "max_quality":
        return base, 0.0, notes + ["整箱总价值已确定，其余线索零增益"]
    if clue.kind == "max_value" and ctx.max_value_known is not None:
        return base, 0.0, notes + ["最高价值已知，零增益"]

    return base, max(0.0, eff), notes


class ClueAdvisor:
    """Buy / auction decisions from scored clue cards."""

    def score_card(self, card: ClueCard, ctx: ClueContext, cfg: OmniConfig) -> tuple[Clue, float, float, list[str]]:
        clue = card.resolved_clue()
        base, eff, notes = score_clue(clue, ctx, cfg)
        return clue, base, eff, notes

    def decide_buy(self, card: ClueCard, ctx: ClueContext, cfg: OmniConfig) -> ClueDecision:
        clue, base, eff, notes = self.score_card(card, ctx, cfg)
        if card.price is None:
            return ClueDecision("skip", card.slot, None, None, base, eff, 0.0, "无价格信息")
        price = int(card.price)

        if ctx.purchase_slots_left is not None and ctx.purchase_slots_left <= 0:
            return ClueDecision("skip", card.slot, price, 0, base, eff, 0.0, "本轮购买次数已用完")

        if price == 0:
            allow = eff >= 1.0
            return ClueDecision(
                "buy" if allow else "skip", card.slot, 0, 0, base, eff,
                eff + 10.0 if allow else eff,
                "免费线索：" + ("，".join(notes) if notes else "有价值") if allow else "免费但信息价值不足",
            )

        if ctx.balance is not None and price > ctx.balance:
            return ClueDecision("skip", card.slot, price, 0, base, eff, 0.0, "余额不足")

        min_score = cfg.buy_min_score_early if ctx.round_num <= 2 else cfg.buy_min_score_late
        pps = max(1000.0, float(cfg.clue_price_per_score))
        # 同质覆盖：同种线索再买一次，增益乘 0.05（不是 0：仍可能翻转结论，但不值钱）
        if clue.kind in tuple(ctx.bought_kinds or ()):
            eff = eff * HOMOGENEOUS_COVER_FACTOR
            notes = notes + [f"{clue.kind} 类线索本局已买过，同质覆盖增益 ×{HOMOGENEOUS_COVER_FACTOR}"]
        cap = int(math.floor(eff * pps * INFO_REALIZE_RATIO))
        if cfg.max_clue_buy_cost > 0:
            cap = min(cap, int(cfg.max_clue_buy_cost))
        if cfg.max_match_clue_spend > 0:
            cap = min(cap, max(0, int(cfg.max_match_clue_spend) - int(ctx.spent)))
        if ctx.balance is not None:
            cap = min(cap, int(ctx.balance))

        allow = eff >= min_score and price <= cap and eff > 0
        utility = eff - price / pps
        if allow:
            reason = f"RL买卡：效用 {eff:.2f} ≥ {min_score:.1f}，价 {price:,} ≤ 上限 {cap:,}"
            if notes:
                reason += "（" + "；".join(notes) + "）"
        else:
            if eff < min_score:
                reason = f"信息分不足：{eff:.2f} < {min_score:.1f}"
            elif price > cap:
                reason = f"报价 {price:,} 超过上限 {cap:,}"
            else:
                reason = "不满足购买条件"
            if notes:
                reason += "（" + "；".join(notes) + "）"
        return ClueDecision("buy" if allow else "skip", card.slot, price, cap, base, eff, round(utility, 3), reason)

    def select_buy(self, cards: Iterable[ClueCard], ctx: ClueContext, cfg: OmniConfig) -> Optional[ClueDecision]:
        best: Optional[ClueDecision] = None
        for card in cards:
            dec = self.decide_buy(card, ctx, cfg)
            if dec.action == "buy" and (best is None or dec.utility > best.utility):
                best = dec
        return best

    def decide_auction(self, cards: Iterable[ClueCard], ctx: ClueContext, cfg: OmniConfig) -> ClueDecision:
        cards = list(cards)
        leading = [c for c in cards if c.leading]
        if leading and all(c.leading for c in cards):
            return ClueDecision("wait", leading[0].slot, None, None, 0.0, 0.0, 0.0, "当前已领先，等待其他人报价")

        min_score = cfg.auction_min_score_early if ctx.round_num <= 2 else cfg.auction_min_score_late
        pps = max(1000.0, float(cfg.auction_price_per_score))
        best: Optional[ClueDecision] = None
        for card in cards:
            if card.leading:
                continue
            clue, base, eff, notes = self.score_card(card, ctx, cfg)
            if card.next_bid is None:
                continue
            next_bid = int(card.next_bid)
            if eff < min_score or eff <= 0:
                continue

            if eff >= cfg.auction_mult_high_score:
                mult = int(cfg.auction_mult_high)
            elif eff >= 6.0:
                mult = int(cfg.auction_mult_mid)
            else:
                mult = int(cfg.auction_mult_low)

            base_price = int(card.price) if card.price and card.price > 0 else next_bid
            cap = base_price * mult
            cap = min(cap, int(math.floor(eff * pps)))
            if cfg.max_clue_auction_cost > 0:
                cap = min(cap, int(cfg.max_clue_auction_cost))
            if cfg.max_match_clue_spend > 0:
                cap = min(cap, max(0, int(cfg.max_match_clue_spend) - int(ctx.spent)))
            if ctx.balance is not None:
                cap = min(cap, int(ctx.balance))
            if cap <= 0 or next_bid > cap:
                continue

            utility = eff - next_bid / pps
            reason = f"RL竞拍：效用 {eff:.2f}（{mult}x），下一口 {next_bid:,} ≤ 上限 {cap:,}"
            if notes:
                reason += "（" + "；".join(notes) + "）"
            dec = ClueDecision("bid", card.slot, next_bid, cap, base, eff, round(utility, 3), reason)
            if best is None or dec.utility > best.utility:
                best = dec
        if best is not None:
            return best
        return ClueDecision("pass", None, None, 0, 0.0, 0.0, 0.0, "无值得竞拍的线索或全部超出上限")
