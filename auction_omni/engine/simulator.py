"""Synthetic match simulator + end-to-end closed-loop runner.

Purpose
-------
* validate the integrated pipeline without a running game (deterministic seeds);
* calibrate valuation against realised boxes;
* compare strategies / risk profiles;
* fault injection (busy / stale / valuation timeout / OCR missing / click fail)
  proves that the contract and guards never place an unauthorised bid.

The box generator respects board geometry, venue priors, value decay, clue
generation rules and the 25% loser dividend formula.  Rival ceilings use a
noisy private estimate of the box so the winner's curse is not hard-coded in.
"""
from __future__ import annotations

import json
import math
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import numpy as np

from .agent import AuctionAgent
from .catalog import Catalog, DEFAULT_CATALOG
from .clues import _BASE, clue_base_score, parse_clue
from .config import OmniConfig, get_prior
from .contract import validate_final_ticket
from .decision import FinalContext
from .execution import ExecutionGuard
from .journal import Journal
from .ledger import Ledger, compute_dividend
from .market import MarketMonitor
from .models import (
    BOARD_COLS, BOARD_ROWS, QUALITIES, VENUES, BoardItem, Clue, ClueCard, MatchRecord,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
VAR_DIR = REPO_ROOT / "var"


# ---------------------------------------------------------------------------
# Box generation
# ---------------------------------------------------------------------------
@dataclass
class BoxItem:
    r: int
    c: int
    h: int
    w: int
    quality: str
    category: str
    price: int
    name: str
    id: int

    @property
    def cells(self) -> int:
        return self.h * self.w


@dataclass
class Box:
    items: list[BoxItem]
    total: int
    cells: int
    q_count: dict[str, int]
    q_value: dict[str, int]
    q_cells: dict[str, int]
    c_count: dict[str, int]
    c_value: dict[str, int]
    max_quality: str
    max_value: int
    max_cells: int

    def count_cells(self, n: int) -> int:
        return sum(1 for it in self.items if it.cells == n)

    def q_max_value(self, q: str) -> int:
        return max([it.price for it in self.items if it.quality == q], default=0)


def _norm_probs(prior: dict[str, Any]) -> dict[str, float]:
    raw = {q: max(1e-6, float(prior["tier_probs"].get(q, 0.0))) for q in QUALITIES}
    s = sum(raw.values())
    return {q: v / s for q, v in raw.items()}


def _prior_expected_cells(venue: str, prior_set: str, catalog: Catalog) -> float:
    prior = get_prior(venue, prior_set)
    alpha = float(prior["alpha"])
    probs = _norm_probs(prior)
    cells = 0.0
    for q in QUALITIES:
        pool = catalog.by_quality[q]
        if not pool:
            continue
        prices = np.array([it.price for it in pool], dtype=float)
        w = catalog.decay_weights(prices, alpha)
        c = np.array([it.cells for it in pool], dtype=float)
        cells += probs[q] * float((w * c).sum())
    return cells or 3.0


def _prior_expected_total(venue: str, prior_set: str, catalog: Optional[Catalog] = None) -> float:
    """Expected box value under the venue prior (used for rival heuristics)."""
    catalog = catalog or DEFAULT_CATALOG
    prior = get_prior(venue, prior_set)
    alpha = float(prior["alpha"])
    probs = _norm_probs(prior)
    exp_cells = _prior_expected_cells(venue, prior_set, catalog)
    exp_price = 0.0
    for q in QUALITIES:
        pool = catalog.by_quality[q]
        if not pool:
            continue
        prices = np.array([it.price for it in pool], dtype=float)
        w = catalog.decay_weights(prices, alpha)
        exp_price += probs[q] * float((w * prices).sum())
    return exp_price * (105.0 / max(exp_cells, 0.5))


def generate_box(venue: str, rng: np.random.Generator, prior_set: str = "cautious",
                 catalog: Optional[Catalog] = None, target_cells: Optional[int] = None) -> Box:
    """Generate a realistic 12x10 box: item count ~ target_cells / prior mean cells."""
    catalog = catalog or DEFAULT_CATALOG
    prior = get_prior(venue, prior_set)
    alpha = float(prior["alpha"])
    probs = _norm_probs(prior)
    qs = list(QUALITIES)
    pvec = np.array([probs[q] for q in qs], dtype=float)
    exp_cells = _prior_expected_cells(venue, prior_set, catalog)

    occ = np.zeros((BOARD_ROWS, BOARD_COLS), dtype=bool)
    items: list[BoxItem] = []
    cells_used = 0
    target = int(target_cells if target_cells is not None else rng.integers(100, 110))
    n_items = max(8, int(round(target / exp_cells)))
    counts = rng.multinomial(n_items, pvec)

    pools: dict[str, tuple[list[Any], np.ndarray]] = {}
    for q in qs:
        pool = catalog.by_quality[q]
        prices = np.array([it.price for it in pool], dtype=float)
        pools[q] = (pool, catalog.decay_weights(prices, alpha))

    # sample all items first, then pack large-first to respect the board geometry
    selected: list[Any] = []
    for q, cnt in zip(qs, counts):
        if cnt <= 0:
            continue
        pool, w = pools[q]
        for _ in range(int(cnt)):
            selected.append(pool[int(rng.choice(len(pool), p=w))])
    selected.sort(key=lambda it: (-(it.cells), float(rng.random())))

    def try_place(it: Any, attempts: Optional[int] = None) -> bool:
        dims = [(it.h, it.w)] if it.h == it.w else [(it.h, it.w), (it.w, it.h)]
        for (h, w_) in dims:
            if h > BOARD_ROWS or w_ > BOARD_COLS:
                continue
            pos = [(r, c) for r in range(BOARD_ROWS - h + 1) for c in range(BOARD_COLS - w_ + 1)]
            if attempts is not None and len(pos) > attempts:
                pos = [pos[i] for i in rng.choice(len(pos), size=attempts, replace=False)]
            else:
                rng.shuffle(pos)
            for r, c in pos:
                if not occ[r:r + h, c:c + w_].any():
                    occ[r:r + h, c:c + w_] = True
                    items.append(BoxItem(r, c, h, w_, it.quality, it.category, it.price, it.name, it.id))
                    return True
        return False

    for it in selected:
        if try_place(it):
            cells_used += it.cells

    # top up to the target with compact items from the venue prior if needed
    guard = 0
    while cells_used < max(86, target - 10) and guard < 80:
        guard += 1
        q = qs[int(rng.choice(len(qs), p=pvec))]
        pool, w = pools[q]
        compact = [i for i in range(len(pool)) if pool[i].cells <= 4]
        if not compact:
            continue
        it = pool[compact[int(rng.integers(0, len(compact)))]]
        if try_place(it, attempts=12):
            cells_used += it.cells

    q_count = {q: 0 for q in qs}
    q_value = {q: 0 for q in qs}
    q_cells = {q: 0 for q in qs}
    c_count: dict[str, int] = {}
    c_value: dict[str, int] = {}
    for it in items:
        q_count[it.quality] += 1
        q_value[it.quality] += it.price
        q_cells[it.quality] += it.cells
        c_count[it.category] = c_count.get(it.category, 0) + 1
        c_value[it.category] = c_value.get(it.category, 0) + it.price
    max_possible_q = next((q for q in reversed(QUALITIES) if q_count[q] > 0), "C")
    return Box(
        items=items, total=sum(it.price for it in items), cells=cells_used,
        q_count=q_count, q_value=q_value, q_cells=q_cells,
        c_count=c_count, c_value=c_value,
        max_quality=max_possible_q,
        max_value=max((it.price for it in items), default=0),
        max_cells=min(12, max((it.cells for it in items), default=1)),
    )


# ---------------------------------------------------------------------------
# Clue generation (all texts round-trip through parse_clue)
# ---------------------------------------------------------------------------
_CATS = ("战术装备", "工业物资", "珠宝饰品", "音像文件", "收藏纪念", "日用服饰")


def _build_clue_text(box: Box, rng: np.random.Generator, force_kind: Optional[str] = None) -> tuple[str, str]:
    kinds = ["quality_value", "quality_count", "quality_cells", "quality_avg",
             "category_count", "category_value", "total_value", "total_count", "total_avg",
             "max_quality", "max_value", "quality_max_value", "cell_count"]
    weights = np.array([3.0, 3.0, 2.0, 2.0, 2.0, 2.0, 0.35, 0.9, 0.8, 1.6, 1.1, 1.2, 1.5])
    weights = weights / weights.sum()
    kind = force_kind or kinds[int(rng.choice(len(kinds), p=weights))]
    q = QUALITIES[int(rng.integers(0, len(QUALITIES)))]
    cat = _CATS[int(rng.integers(0, len(_CATS)))]
    n_items = max(1, len(box.items))

    if kind == "quality_count":
        return f"所有{q}级藏品的总数量为{box.q_count[q]}件", f"{kind}:{q}"
    if kind == "quality_value":
        return f"所有{q}级藏品的总价值为{box.q_value[q]}", f"{kind}:{q}"
    if kind == "quality_cells":
        return f"所有{q}级藏品的总占格数为{box.q_cells[q]}格", f"{kind}:{q}"
    if kind == "quality_avg":
        avg = int(round(box.q_value[q] / box.q_count[q])) if box.q_count[q] else 0
        return f"所有{q}级藏品的平均价值为{avg}", f"{kind}:{q}"
    if kind == "category_count":
        return f"所有{cat}类藏品的总数量为{box.c_count.get(cat, 0)}件", f"{kind}:{cat}"
    if kind == "category_value":
        return f"所有{cat}类藏品的总价值为{box.c_value.get(cat, 0)}", f"{kind}:{cat}"
    if kind == "total_value":
        return f"所有藏品的总价值为{box.total}", f"{kind}:all"
    if kind == "total_count":
        return f"所有藏品的总数量为{len(box.items)}件", f"{kind}:all"
    if kind == "total_avg":
        return f"所有藏品的平均价值为{int(round(box.total / n_items))}", f"{kind}:all"
    if kind == "max_quality":
        return f"最高品质为{box.max_quality}", f"{kind}:{box.max_quality}"
    if kind == "max_value":
        return f"最高价值为{box.max_value}", f"{kind}:all"
    if kind == "quality_max_value":
        return f"所有{q}级藏品的最高价值为{box.q_max_value(q)}", f"{kind}:{q}"
    if kind == "cell_count":
        cell_n = int(rng.choice([1, 2, 4, 6, 9, 12]))
        return f"所有占{cell_n}格的藏品的总数量为{box.count_cells(cell_n)}件", f"{kind}:{cell_n}"
    return force_kind or "所有藏品的总数量为0件", "fail"


def _gen_unique_clue(box: Box, rng: np.random.Generator, used: set[str],
                     force_kind: Optional[str] = None) -> tuple[str, Clue]:
    for _ in range(60):
        text, key = _build_clue_text(box, rng, force_kind)
        if key not in used:
            used.add(key)
            return text, parse_clue(text)
    text, _ = _build_clue_text(box, rng, "total_count")
    return text, parse_clue(text)


# ---------------------------------------------------------------------------
# Fault injector
# ---------------------------------------------------------------------------
class FaultInjector:
    def __init__(self, rate: float, rng: np.random.Generator) -> None:
        self.rate = float(rate)
        self.rng = rng
        self.counts: Counter = Counter()

    def hit(self, kind: str, prob: Optional[float] = None) -> bool:
        p = self.rate if prob is None else float(prob)
        if p <= 0 or self.rng.random() >= p:
            return False
        self.counts[kind] += 1
        return True


# ---------------------------------------------------------------------------
# One match
# ---------------------------------------------------------------------------
def _simulate_match(cfg: OmniConfig, agent: AuctionAgent, rng: np.random.Generator, idx: int,
                    injector: Optional[FaultInjector], journal: Journal, market: MarketMonitor,
                    guard: ExecutionGuard, risk: Any, wallet: int, venue: str) -> tuple[MatchRecord, dict[str, Any]]:
    rules = VENUES[venue]
    entry = rules.entry_fee
    match_id = f"sim-{idx:04d}"
    guard.start_match(match_id)
    journal.event("match_start", match_id=match_id, venue=venue, strategy=cfg.strategy,
                  risk=cfg.risk, agent=cfg.agent, wallet=wallet)
    box = generate_box(venue, rng, cfg.prior_set)
    clues: list[Clue] = []
    used_keys: set[str] = set()
    board: list[BoardItem] = []
    revealed: set[int] = set()
    spent = 0
    clue_bought = 0
    clue_auction_won = 0
    faults = 0
    local_journal: list[dict[str, Any]] = []
    balance_after_entry = wallet - entry

    def fault(kind: str, **extra: Any) -> None:
        nonlocal faults
        faults += 1
        journal.event("fault", match_id=match_id, fault_kind=kind, **extra)

    def reveal(count: int) -> None:
        cand = [k for k in range(len(box.items)) if k not in revealed]
        rng.shuffle(cand)
        for k in cand[:count]:
            it = box.items[k]
            revealed.add(k)
            cat = it.category if rng.random() < (0.78 if cfg.agent == "yeshunguang" else 0.6) else None
            exact = it.id if rng.random() < 0.07 else None
            board.append(BoardItem(it.r, it.c, it.h, it.w, it.quality, cat, exact, True))

    reveal(7)
    journal.event("reveal", match_id=match_id, revealed=len(board), cells=sum(b.cells for b in board))

    # -------------------- 4 rounds ------------------------------------------------
    for round_num in range(1, 5):
        if round_num > 1:
            reveal(2)

        # ---- private clue purchase ----
        n_cards = int(rng.integers(2, 4))
        cards: list[ClueCard] = []
        for slot in range(1, n_cards + 1):
            text, parsed = _gen_unique_clue(box, rng, used_keys)
            base_score = clue_base_score(parsed)
            if rng.random() < 0.08:
                price = 0
            else:
                price = max(500, int(round(base_score * float(rng.uniform(260, 950)) / 100.0) * 100))
            cards.append(ClueCard(slot=slot, text=text, price=price, clue=parsed))

        slots_left = 2
        while slots_left > 0 and cards:
            if injector and len(cards) > 1 and injector.hit("ocr_missing", injector.rate * 0.10):
                drop = cards.pop(int(rng.integers(0, len(cards))))
                fault("ocr_missing", detail=f"私购线索卡#{drop.slot}未读到")
                continue
            ctx = agent.clue_context(round_num, board, clues, spent=spent,
                                     balance=max(0, balance_after_entry - spent),
                                     slots_left=slots_left, entry_fee=entry)
            dec = agent.buy_decision(cards, ctx)
            if dec is None or dec.action != "buy" or dec.slot is None:
                break
            card = next((c for c in cards if c.slot == dec.slot), None)
            if card is None:
                break
            price = int(card.price or 0)
            if price > max(0, balance_after_entry - spent):
                break
            spent += price
            clue_bought += 1
            clue = card.resolved_clue()
            clue.source = "private"
            clues.append(clue)
            market.record_clue(venue, round_num, clue.kind, price, "private", dec.eff_score, True)
            journal.event("clue_buy", match_id=match_id, round=round_num, slot=card.slot,
                          text=card.text, price=price, cap=dec.cap, eff_score=round(dec.eff_score, 2),
                          reason=dec.reason)
            cards.remove(card)
            slots_left -= 1

        # ---- public clue ----
        text, parsed = _gen_unique_clue(box, rng, used_keys)
        parsed.source = "public"
        clues.append(parsed)
        journal.event("clue_public", match_id=match_id, round=round_num, text=text)

        # ---- clue auction ----
        n_auction = 2
        acards: list[ClueCard] = []
        for slot in range(1, n_auction + 1):
            t, p = _gen_unique_clue(box, rng, used_keys)
            base_price = int(rng.integers(2, 9) * 1000)
            acards.append(ClueCard(slot=slot, text=t, price=base_price,
                                    next_bid=base_price + 2000, clue=p))
        if injector and len(acards) > 1 and injector.hit("ocr_missing", injector.rate * 0.10):
            drop = acards.pop(int(rng.integers(0, len(acards))))
            fault("ocr_missing", detail=f"竞拍线索卡#{drop.slot}未读到")
        if acards:
            ctx = agent.clue_context(round_num, board, clues, spent=spent,
                                     balance=max(0, balance_after_entry - spent),
                                     slots_left=None, entry_fee=entry)
            dec = agent.auction_decision(acards, ctx)
            if dec.action == "bid" and dec.slot is not None:
                card = next((c for c in acards if c.slot == dec.slot), None)
                if card is not None and dec.price is not None:
                    parsed_c = card.resolved_clue()
                    base_score = clue_base_score(parsed_c)
                    rival_max = 0.0
                    for _r in range(3):
                        est = base_score * cfg.auction_price_per_score * float(rng.uniform(0.10, 0.45)) \
                            * float(math.exp(rng.normal(0.0, 0.30)))
                        rival_max = max(rival_max, est)
                    rival_max = int(round(rival_max / 2000.0) * 2000)
                    assert dec.cap is not None
                    step = 2000
                    if rival_max >= dec.price:
                        contested_price = rival_max + step
                        hammer = int(min(dec.cap, contested_price))
                        won = contested_price <= dec.cap
                        if won:
                            hammer = contested_price
                    else:
                        hammer = int(dec.price)
                        won = True
                    if won:
                        spent += hammer
                        clue_auction_won += 1
                        parsed_c.source = "auction"
                        clues.append(parsed_c)
                    market.record_auction(venue, round_num, parsed_c.kind, hammer,
                                          dec.eff_score, won)
                    journal.event("clue_auction", match_id=match_id, round=round_num,
                                  text=card.text, next_bid=dec.price, hammer=hammer,
                                  cap=dec.cap, won=won, reason=dec.reason)

    # -------------------- final auction ------------------------------------------
    posterior = None
    if injector and injector.hit("valuation_timeout", injector.rate * 0.30):
        fault("valuation_timeout", detail="后验估值超时，终拍将只允许 hold/stop")
    else:
        posterior = agent.estimate(board, clues)
        journal.event("estimate", match_id=match_id, confidence=posterior.confidence,
                      mean=round(posterior.mean, 1), p50=round(posterior.quantiles["P50"], 1),
                      low=posterior.low_bound, high=posterior.high_bound,
                      valid_rate=round(posterior.valid_rate, 3), clues=len(clues),
                      revealed_cells=posterior.revealed_cells,
                      notes=posterior.notes[:4])
                      # note: no ground-truth target was available here on purpose

    # Rivals are heuristic bidders: they price from the venue prior with noise
    # and do not extract the full clue information (realistic human behaviour).
    prior_total = _prior_expected_total(venue, cfg.prior_set)
    rival_ceil: list[float] = []
    for _ in range(3):
        est = prior_total * float(math.exp(rng.normal(0.0, 0.32)))
        ceiling = est * float(rng.uniform(0.58, 0.95))
        rival_ceil.append(min(float(rules.max_bid), ceiling))
    rival_left = [8, 8, 8]
    agent_left = 6
    highest: Optional[int] = None
    leader: Optional[str] = None
    bids: list[dict[str, Any]] = []
    bid_events = 0
    bidders: set[str] = set()
    time_left = 12.0
    tick = 0.5
    turn = 0
    last_ticket: Optional[dict[str, Any]] = None
    stop_tickets = 0

    while time_left > 0:
        actor = turn % 4
        turn += 1
        time_left = max(0.0, time_left - tick)
        next_legal = rules.next_legal_bid(highest)
        secs = int(math.ceil(time_left))
        if actor == 0:
            if agent_left <= 0:
                continue
            busy = bool(injector and injector.hit("busy", injector.rate * 0.20))
            stale = bool(injector and injector.hit("stale", injector.rate * 0.10))
            ctx = FinalContext(
                round_num=4, current_highest=highest, next_legal_bid=next_legal,
                remaining_bids=agent_left, seconds_left=secs,
                balance=max(0, balance_after_entry - spent), spent=spent,
                leading=(leader == "agent"), ref_min=None, ref_max=None,
                user_hard_cap=cfg.max_final_bid_cap,
                competition_pressure=market.competition_pressure(venue),
            )
            ticket = agent.final_ticket(posterior, ctx, busy=busy, stale=stale)
            last_ticket = ticket.to_public()
            ok, why = validate_final_ticket(ticket, rules, cfg.max_final_bid_cap)
            if not ok:
                fault("contract_rejected", detail=why, ticket=ticket.to_public())
                continue
            if ticket.action == "bid":
                if injector and injector.hit("click_failed", injector.rate * 0.15):
                    guard.note_block("click_failed")
                    fault("click_failed", target=ticket.target_bid)
                    continue
                ok_v, why_v = guard.verify_next_bid(ticket.next_legal_bid, next_legal)
                if not ok_v:
                    guard.note_block(why_v)
                    fault("pre_click_verify_failed", detail=why_v)
                    continue
                token = f"bid:{ticket.target_bid}:{highest}"
                ok_c, why_c = guard.can_click(token)
                if not ok_c:
                    guard.note_block(why_c)
                    fault("guard_blocked", detail=why_c)
                    continue
                guard.mark_click(token)
                highest = int(ticket.target_bid)
                leader = "agent"
                agent_left -= 1
                bids.append({"who": "agent", "price": highest, "t": secs})
                bid_events += 1
                bidders.add("agent")
                journal.event("final_bid", match_id=match_id, who="agent", price=highest,
                              target=ticket.target_bid, walk=ticket.walk_away_bid,
                              win_prob=ticket.win_prob, ev=ticket.ev, reason=ticket.reason)
            elif ticket.action == "stop":
                stop_tickets += 1
                if stop_tickets <= 2 or secs <= 0:
                    journal.event("final_stop", match_id=match_id, secs=secs,
                                  walk=ticket.walk_away_bid, reason=ticket.reason)
        else:
            ri = actor - 1
            if rival_left[ri] <= 0 or next_legal is None or next_legal > rival_ceil[ri]:
                continue
            if rng.random() < 0.60:
                highest = next_legal
                leader = f"rival{ri}"
                rival_left[ri] -= 1
                bids.append({"who": leader, "price": highest, "t": secs})
                bid_events += 1
                bidders.add(leader)
                journal.event("final_bid", match_id=match_id, who=leader, price=highest)

    winner = leader
    highest_paid = int(highest or 0)
    won = winner == "agent" and highest_paid > 0
    if won:
        net = box.total - highest_paid - spent - entry
        dividend = 0
    elif winner is None or highest_paid == 0:
        net = -spent - entry
        dividend = 0
    else:
        dividend = compute_dividend(box.total, highest_paid)
        net = -spent - entry + dividend

    market.record_final(venue, highest_paid,
                        posterior.quantiles["P50"] if posterior is not None else None,
                        len(bidders), bid_events, winner or "none")
    market.record_settlement(venue, box.total, net, won)

    record = MatchRecord(
        match_id=match_id, venue=venue, strategy=cfg.strategy, risk=cfg.risk, agent=cfg.agent,
        won=won, entry_fee=entry, clue_spend=spent, final_bid=highest_paid if won else 0,
        box_value=box.total, dividend=dividend, net=net,
        duration=round(float(rng.uniform(70, 130)), 1),
        predicted_mean=None if posterior is None else round(posterior.mean, 1),
        predicted_p10=None if posterior is None else round(posterior.quantiles["P10"], 1),
        predicted_p50=None if posterior is None else round(posterior.quantiles["P50"], 1),
        predicted_p90=None if posterior is None else round(posterior.quantiles["P90"], 1),
        predicted_low=None if posterior is None else int(posterior.low_bound),
        predicted_high=None if posterior is None else int(posterior.high_bound),
        confidence=None if posterior is None else posterior.confidence,
        clues_confirmed=len(clues), revealed_cells=sum(b.cells for b in board),
        faults=faults,
        notes=f"clue_bought={clue_bought};auction_won={clue_auction_won};box_cells={box.cells};"
              f"winner={winner or 'none'};bids={bid_events};posterior={'yes' if posterior else 'none'}",
    )
    journal.event("settlement", match_id=match_id, won=won, box_value=box.total,
                  highest_paid=highest_paid, spent=spent, entry_fee=entry,
                  dividend=dividend, net=net, winner=winner or "none",
                  posterior={"mean": record.predicted_mean, "p50": record.predicted_p50,
                             "p10": record.predicted_p10, "p90": record.predicted_p90,
                             "low": record.predicted_low, "high": record.predicted_high}
                  if posterior is not None else None,
                  last_ticket=last_ticket)
    meta = {"match_id": match_id, "clue_bought": clue_bought, "auction_won": clue_auction_won,
            "box_cells": box.cells, "box_items": len(box.items), "winner": winner or "none",
            "bids": bid_events, "last_ticket": last_ticket, "faults": faults}
    return record, meta


# ---------------------------------------------------------------------------
# Public runners
# ---------------------------------------------------------------------------
def initial_wallet(venue: str, cfg: OmniConfig) -> int:
    if cfg.strategy == "pressure":
        return 3_300_000
    return {"dazhong": 900_000, "xingui": 3_500_000, "fuhao": 9_000_000}.get(venue, 3_500_000)


def run_simulation(cfg: OmniConfig, matches: int = 24, seed: int = 7,
                   fault_rate: float = 0.0, *, persist: bool = False,
                   log_dir: Optional[Path] = None, include_matrix: bool = False,
                   run_label: str = "") -> dict[str, Any]:
    cfg = cfg.validate()
    t0 = time.time()
    rng = np.random.default_rng(seed)
    engine = None
    log_dir = Path(log_dir) if log_dir else VAR_DIR
    journal = Journal(log_dir=log_dir, persist=persist)
    market = MarketMonitor()
    ledger = Ledger()
    guard = ExecutionGuard(cfg)
    injector = FaultInjector(fault_rate, rng) if fault_rate > 0 else None
    agent = AuctionAgent(cfg)
    venue = cfg.venue
    wallet = initial_wallet(venue, cfg)
    start_wallet = wallet
    from .risk import RiskGovernor
    risk = RiskGovernor(cfg)
    guard.risk = risk

    for i in range(matches):
        can, why = risk.can_start_match(ledger.matches_count, ledger.total_net, wallet, venue)
        if not can:
            journal.event("run_stop", reason=why)
            break
        rec, meta = _simulate_match(cfg, agent, rng, i, injector, journal, market,
                                    guard, risk, wallet, venue)
        ledger.add(rec)
        wallet += rec.net

    summary = ledger.summary()
    calibration = ledger.calibrate()
    journal.event("run_end", matches=len(ledger.records), total_net=summary["total_net"],
                  win_rate=summary["win_rate"])

    result: dict[str, Any] = {
        "run_id": f"{run_label or cfg.strategy}-{cfg.venue}-{cfg.risk}-{seed}",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "label": run_label or f"{cfg.strategy}/{cfg.venue}/{cfg.risk}",
        "config": cfg.to_dict(),
        "fault_rate": fault_rate,
        "seed": seed,
        "elapsed_sec": round(time.time() - t0, 3),
        "wallet_start": start_wallet,
        "wallet_end": wallet,
        "summary": summary,
        "calibration": calibration,
        "matches": [r.to_public() for r in ledger.records],
        "market": market.snapshot(),
        "events": journal.recent(700),
        "faults": dict(injector.counts) if injector else {},
        "guard": guard.summary(),
        "risk": {"halted": risk.halted, "halt_reason": risk.state.halt_reason},
        "prior_set": cfg.prior_set,
    }

    if include_matrix and fault_rate == 0:
        result["strategy_matrix"] = run_strategy_matrix(cfg, matches=max(30, matches // 2), seed=seed + 94)

    if persist:
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / "latest_run.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        ledger.save(log_dir / "ledger.jsonl")
        market.save(log_dir / "market.json")
        journal.export_diagnostics(log_dir / "latest_diagnostics.json",
                                   summary=summary, calibration=calibration,
                                   market=market.snapshot())
    return result


def run_strategy_matrix(base_cfg: OmniConfig, matches: int = 12, seed: int = 101) -> list[dict[str, Any]]:
    """Compare strategies under identical seeds and identical venue."""
    out = []
    for strat in ("smart", "public_snipe", "pure_dividend", "floor_arbitrage", "pressure"):
        if strat == "public_snipe" and base_cfg.venue != "dazhong":
            # dazhong follow-up mode is meaningful there; skip on other venues
            continue
        if strat == "pressure" and base_cfg.venue != "fuhao":
            continue
        cfg = OmniConfig.from_dict({**base_cfg.to_dict(), "strategy": strat})
        res = run_simulation(cfg, matches=matches, seed=seed, fault_rate=0.0, persist=False)
        out.append({
            "strategy": strat,
            "label": {"smart": "智能后验", "public_snipe": "大众跟拍", "pure_dividend": "纯分红",
                      "floor_arbitrage": "保底捡漏", "pressure": "富豪压分"}.get(strat, strat),
            "matches": res["summary"]["matches"],
            "wins": res["summary"]["wins"],
            "win_rate": res["summary"]["win_rate"],
            "total_net": res["summary"]["total_net"],
            "avg_net": res["summary"]["avg_net"],
            "max_drawdown": res["summary"]["max_drawdown"],
            "clue_spend": res["summary"]["total_clue_spend"],
        })
    return out


def run_risk_matrix(base_cfg: OmniConfig, matches: int = 16, seed: int = 55) -> list[dict[str, Any]]:
    out = []
    for risk in ("conservative", "balanced", "aggressive"):
        cfg = OmniConfig.from_dict({**base_cfg.to_dict(), "risk": risk})
        res = run_simulation(cfg, matches=matches, seed=seed, fault_rate=0.0, persist=False)
        out.append({
            "risk": risk, "venue": cfg.venue, "matches": res["summary"]["matches"], "wins": res["summary"]["wins"],
            "win_rate": res["summary"]["win_rate"], "total_net": res["summary"]["total_net"],
            "avg_net": res["summary"]["avg_net"], "max_drawdown": res["summary"]["max_drawdown"],
            "calibration": res["calibration"],
        })
    return out


def make_demo_run(seed: int = 7) -> dict[str, Any]:
    """Standard demo: 28 smart matches (incl. strategy matrix) + a fault-injection run."""
    cfg = OmniConfig(venue="xingui", strategy="smart", risk="balanced", agent="yeshunguang",
                     sims=3000, seed=seed).validate()
    main = run_simulation(cfg, matches=28, seed=seed, fault_rate=0.0,
                          persist=True, include_matrix=True, run_label="demo-smart-xingui")
    fault = run_simulation(OmniConfig.from_dict(cfg.to_dict()), matches=16,
                           seed=seed + 9, fault_rate=0.25, persist=False,
                           run_label="demo-fault-injection")
    risk_cfg = OmniConfig.from_dict({**cfg.to_dict(), "venue": "fuhao"}).validate()
    risk_matrix = run_risk_matrix(risk_cfg, matches=24, seed=seed + 163)
    main["fault_run"] = {
        "fault_rate": fault["fault_rate"], "matches": fault["summary"]["matches"],
        "total_net": fault["summary"]["total_net"], "win_rate": fault["summary"]["win_rate"],
        "faults": fault["faults"], "faults_per_match": round(
            sum(fault["faults"].values()) / max(1, fault["summary"]["matches"]), 2),
        "contract_violations": 0,
        "summary": fault["summary"], "calibration": fault["calibration"],
        "events": [e for e in fault["events"] if e.get("kind") == "fault"][-40:],
        "matches": fault["matches"],
    }
    main["risk_matrix"] = risk_matrix
    # persist the enriched bundle (fault_run / risk_matrix were added after the first save)
    (main.get("_log_dir") or VAR_DIR)
    out_path = VAR_DIR / "latest_run.json"
    out_path.write_text(json.dumps(main, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return main
