"""Execution guard: cooldown, click dedupe, pre-click verification, frame gate.

The concrete screen/OCR layer lives in the OneDragon adapter (or the synthetic
driver in tests).  Everything here is deterministic and unit-testable.
"""
from __future__ import annotations

import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Optional

from .config import OmniConfig
from .contract import validate_final_ticket
from .models import FinalTicket, VENUES
from .risk import RiskGovernor


@dataclass
class GuardState:
    last_click_ts: float = 0.0
    attempts: dict[str, int] = field(default_factory=dict)
    last_token: Optional[str] = None
    last_token_ts: float = 0.0
    current_match_epoch: str = ""
    blocked_reasons: dict[str, int] = field(default_factory=dict)


class ExecutionGuard:
    def __init__(self, cfg: OmniConfig, risk: Optional[RiskGovernor] = None) -> None:
        self.cfg = cfg
        self.risk = risk
        self.state = GuardState()

    # ------------------------------------------------------------------ epochs
    def start_match(self, match_id: str) -> None:
        self.state.current_match_epoch = str(match_id)
        self.state.attempts.clear()
        self.state.last_token = None
        self.state.last_click_ts = 0.0

    # ------------------------------------------------------------------ gating
    def can_click(self, token: str, now: Optional[float] = None) -> tuple[bool, str]:
        """Cooldown + per-action attempt limit + action token debounce."""
        now = time.time() if now is None else now
        if self.risk is not None and self.risk.halted:
            return False, f"risk halted: {self.risk.state.halt_reason}"
        if now - self.state.last_click_ts < float(self.cfg.click_cooldown_sec):
            return False, f"cooldown {self.cfg.click_cooldown_sec}s"
        if token == self.state.last_token and now - self.state.last_token_ts < 1.7:
            return False, "same action token repeated too soon"
        attempts = self.state.attempts.get(token, 0)
        if attempts >= int(self.cfg.max_attempts_per_action):
            return False, f"attempt limit reached for {token} ({attempts})"
        return True, "ok"

    def mark_click(self, token: str, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        self.state.last_click_ts = now
        self.state.last_token = token
        self.state.last_token_ts = now
        self.state.attempts[token] = self.state.attempts.get(token, 0) + 1

    def note_block(self, reason: str) -> None:
        self.state.blocked_reasons[reason] = self.state.blocked_reasons.get(reason, 0) + 1

    # ------------------------------------------------------------------ pre-click verify
    @staticmethod
    def verify_next_bid(expected_next: Optional[int], observed_next: Optional[int]) -> tuple[bool, str]:
        """Must re-read the screen right before clicking: price changed => re-decide."""
        if expected_next is None:
            return False, "missing expected next bid"
        if observed_next is None:
            return False, "missing observed next bid"
        if int(expected_next) != int(observed_next):
            return False, f"price changed: expected {expected_next:,}, observed {observed_next:,}; re-decide"
        return True, "ok"

    def validate_and_gate(self, ticket: FinalTicket, now: Optional[float] = None) -> tuple[bool, str]:
        rules = VENUES.get(ticket.arena)
        ok, reason = validate_final_ticket(ticket, rules, ticket.user_hard_cap)
        if not ok:
            self.note_block(reason)
            return False, reason
        if ticket.action != "bid":
            return True, "no trade"
        token = f"bid:{ticket.target_bid}:{ticket.current_highest}"
        ok, reason = self.can_click(token, now)
        if not ok:
            self.note_block(reason)
            return False, reason
        return True, "ok"

    # ------------------------------------------------------------------ frame gate
    @staticmethod
    def frame_diff(prev: list[float], cur: list[float]) -> float:
        if not prev or not cur or len(prev) != len(cur):
            return 1.0
        return sum(abs(a - b) for a, b in zip(prev, cur)) / max(1, len(prev))

    def frame_changed(self, prev: Optional[list[float]], cur: list[float], threshold: float = 0.004) -> bool:
        if prev is None:
            return True
        return self.frame_diff(prev, cur) >= threshold

    # ------------------------------------------------------------------ summary
    def summary(self) -> dict[str, Any]:
        return {
            "attempts": dict(self.state.attempts),
            "blocked_reasons": dict(self.state.blocked_reasons),
            "last_click_ts": self.state.last_click_ts,
            "current_match_epoch": self.state.current_match_epoch,
        }
