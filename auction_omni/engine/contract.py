"""Single execution contract validator for final-auction tickets.

Mirrors the LS-plan bridge contract (contract_version 1.1.0 semantics):
  * tri-state walk_away_bid:
      > 0  -> may bid up to min(effective_walk_away_bid, user_hard_cap) on legal grid
      == 0 -> explicit stop directive; never place even an opening bid
      None -> ceiling unavailable; only hold / stop are allowed
  * next_legal_bid <= target_bid <= min(effective_walk_away_bid, user_hard_cap)
  * recommended_cap is display-only and is NEVER used to clamp
  * busy / stale / provisional / not-committed decisions must never trade
"""
from __future__ import annotations

from typing import Optional

from .models import VENUES, FinalTicket, VenueRules

ALLOWED_RISK = ("conservative", "balanced", "aggressive")
ALLOWED_ACTIONS = ("bid", "hold", "stop")


def validate_final_ticket(
    ticket: FinalTicket,
    rules: Optional[VenueRules] = None,
    user_hard_cap: Optional[int] = None,
) -> tuple[bool, str]:
    if ticket.phase != "FINAL_BID":
        return False, f"phase must be FINAL_BID, got {ticket.phase}"
    if ticket.risk_profile not in ALLOWED_RISK:
        return False, f"risk_profile must be one of {ALLOWED_RISK}"
    if ticket.action not in ALLOWED_ACTIONS:
        return False, f"action must be one of {ALLOWED_ACTIONS}"
    rules = rules or VENUES.get(ticket.arena)
    if rules is None:
        return False, f"unknown arena {ticket.arena}"

    hard = int(ticket.user_hard_cap if user_hard_cap is None else user_hard_cap or 0)

    # non-executable states must never bid
    blocked = ticket.busy or ticket.stale or ticket.provisional or (not ticket.ready) or (not ticket.committed)
    if blocked:
        if ticket.action == "bid" or ticket.target_bid is not None:
            return False, "non-executable decision (busy/stale/provisional/not-ready) must not bid"
        if ticket.walk_away_bid is not None and ticket.walk_away_bid < 0:
            return False, "walk_away_bid must be non-negative or None"
        return True, "ok (blocked state, no trade)"

    walk = ticket.walk_away_bid
    if walk is not None and walk < 0:
        return False, "walk_away_bid must be non-negative or None"

    # tri-state rules
    if walk is None:
        if ticket.action == "bid" or ticket.target_bid is not None:
            return False, "walk_away_bid is None: ceiling unavailable, must not bid or revive"
        if ticket.effective_walk_away_bid is not None:
            return False, "effective_walk_away_bid must be None when walk_away_bid is None"
        return True, "ok (ceiling unavailable, hold/stop)"

    if walk == 0:
        if ticket.action != "stop":
            return False, "walk_away_bid == 0 is an explicit stop directive"
        if ticket.target_bid is not None:
            return False, "explicit stop must not carry a target bid"
        if ticket.effective_walk_away_bid not in (0, None):
            return False, "effective_walk_away_bid must be 0/None for explicit stop"
        return True, "ok (explicit stop)"

    # walk > 0
    expected_eff = walk if hard <= 0 else min(walk, hard)
    if ticket.effective_walk_away_bid != expected_eff:
        return False, (
            f"effective_walk_away_bid {ticket.effective_walk_away_bid} != min(walk_away, hard) {expected_eff}"
        )
    if walk > rules.max_bid:
        return False, f"walk_away_bid {walk} exceeds venue max bid {rules.max_bid}"

    if ticket.action in ("hold", "stop"):
        if ticket.target_bid is not None:
            return False, f"{ticket.action} must not carry a target bid"
        if ticket.next_legal_bid is not None and not rules.is_legal_bid(ticket.next_legal_bid):
            return False, "next_legal_bid is not on the legal bid grid"
        return True, "ok"

    # action == bid
    if ticket.target_bid is None:
        return False, "bid requires target_bid"
    if ticket.next_legal_bid is None:
        return False, "bid requires next_legal_bid"
    if not rules.is_legal_bid(ticket.next_legal_bid):
        return False, f"next_legal_bid {ticket.next_legal_bid} not on legal grid"
    if not rules.is_legal_bid(ticket.target_bid):
        return False, f"target_bid {ticket.target_bid} not on legal grid"
    expected_next = rules.next_legal_bid(ticket.current_highest)
    if ticket.next_legal_bid != expected_next:
        return False, f"next_legal_bid {ticket.next_legal_bid} != rules.next_legal_bid={expected_next}"
    if ticket.target_bid < ticket.next_legal_bid:
        return False, "target_bid below next legal bid"
    if ticket.target_bid > expected_eff:
        return False, f"target_bid {ticket.target_bid} > effective ceiling {expected_eff}"
    if hard > 0 and ticket.target_bid > hard:
        return False, "target_bid exceeds user hard cap"
    if walk == 0:
        return False, "cannot bid with explicit-zero ceiling"
    return True, "ok"


def is_ticket_wellformed(ticket: FinalTicket) -> bool:
    ok, _ = validate_final_ticket(ticket)
    return ok


def describe_ticket(ticket: FinalTicket) -> str:
    if ticket.action == "bid":
        return (
            f"BID target={ticket.target_bid:,} (next={ticket.next_legal_bid:,}, "
            f"walk={ticket.walk_away_bid:,}, hard={ticket.user_hard_cap:,}) | {ticket.reason}"
        )
    return f"{ticket.action.upper()} walk={ticket.walk_away_bid} | {ticket.reason}"
