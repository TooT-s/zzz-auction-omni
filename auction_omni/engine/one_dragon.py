"""OneDragon adapter skeleton.

This module is the only place that knows about OneDragon-shaped observations.
The pure mapping below is testable without a running game; the actual plugin
entry (plugin/auction_omni/) mirrors the OneDragon 2.6.1 plugin package layout
and must be validated in a real OneDragon environment (Phase 2).

Observation payload (as produced by an OCR/board adapter):
{
  "match_id": "m1", "phase": "FINAL_BID", "round_num": 4, "seconds_left": 4,
  "balance": 3000000, "spent": 40000, "current_highest": 500000,
  "remaining_bids": 3, "leading": false, "ref_min": 0, "user_hard_cap": 0,
  "clues": [{"text": "..."}], "board": [{"r":0,"c":0,"h":1,"w":2,"quality":"A",
             "category": "工业物资", "exact_id": null, "outline": true}],
  "clue_cards": [{"slot":1,"text":"...","price":10000,"next_bid":12000,"leading":false}]
}
"""
from __future__ import annotations

from typing import Any, Optional

from .agent import AuctionAgent
from .clues import parse_clue
from .config import OmniConfig
from .models import BoardItem, Clue, ClueCard, FinalTicket


def observation_to_state(payload: dict[str, Any]) -> dict[str, Any]:
    board = [
        BoardItem(
            r=int(b.get("r", 0)), c=int(b.get("c", 0)), h=int(b.get("h", 1)), w=int(b.get("w", 1)),
            quality=b.get("quality"), category=b.get("category"),
            exact_id=b.get("exact_id"), outline=bool(b.get("outline", True)),
        )
        for b in payload.get("board") or []
    ]
    clues: list[Clue] = []
    for c in payload.get("clues") or []:
        if isinstance(c, Clue):
            clues.append(c)
        elif isinstance(c, str):
            clues.append(parse_clue(c))
        elif isinstance(c, dict):
            parsed = parse_clue(str(c.get("text") or ""))
            parsed.source = str(c.get("source") or "private")
            clues.append(parsed)
    cards = [
        ClueCard(
            slot=int(c.get("slot", i + 1)), text=str(c.get("text") or ""),
            price=c.get("price"), next_bid=c.get("next_bid"), leading=bool(c.get("leading", False)),
        )
        for i, c in enumerate(payload.get("clue_cards") or [])
    ]
    return {
        "match_id": str(payload.get("match_id") or "live"),
        "phase": str(payload.get("phase") or "UNKNOWN"),
        "panel": payload.get("panel"),
        "round_num": int(payload.get("round_num") or 1),
        "seconds_left": payload.get("seconds_left"),
        "balance": payload.get("balance"),
        "spent": int(payload.get("spent") or 0),
        "current_highest": payload.get("current_highest"),
        "remaining_bids": payload.get("remaining_bids"),
        "leading": bool(payload.get("leading", False)),
        "ref_min": payload.get("ref_min"),
        "ref_max": payload.get("ref_max"),
        "user_hard_cap": int(payload.get("user_hard_cap") or 0),
        "board": board, "clues": clues, "clue_cards": cards,
        "competition_pressure": float(payload.get("competition_pressure") or 0.0),
    }


class OneDragonBridge:
    """Stateless-per-observation bridge; returns JSON-friendly commands."""

    def __init__(self, cfg: OmniConfig) -> None:
        self.cfg = cfg.validate()
        self.agent = AuctionAgent(self.cfg)

    def _blocked_final(self, reason: str, confidence: str = "low") -> dict[str, Any]:
        """Non-executable FINAL_BID ticket: hold with no ceiling (never revive)."""
        from .contract import validate_final_ticket
        from .models import VENUES
        ticket = FinalTicket(
            arena=self.cfg.venue, risk_profile=self.cfg.risk, action="hold",
            walk_away_bid=None, effective_walk_away_bid=None, recommended_cap=0,
            target_bid=None, reason=reason, mode=self.cfg.strategy,
            ready=False, committed=True, confidence=confidence,
        )
        ok, why = validate_final_ticket(ticket, VENUES[self.cfg.venue], self.cfg.max_final_bid_cap)
        return {
            "phase": "FINAL_BID", "blocked": True, "blocked_reason": reason,
            "ticket": ticket.to_public(), "contract_ok": ok, "contract_reason": why,
            "execute": False, "posterior": None,
        }

    def handle(self, payload: dict[str, Any]) -> dict[str, Any]:
        st = observation_to_state(payload)
        phase = st["phase"]
        rules_entry = self.agent.cfg.venue
        balance = st["balance"]

        # Only these phases have decisions; everything else is reported as-is
        # (the node layer handles navigation / clicking).
        if phase not in ("CLUE_BUY", "CLUE_AUCTION", "FINAL_BID"):
            return {"phase": phase, "decision": None, "supported": False,
                    "note": "非决策阶段，由节点层处理" if phase not in ("UNKNOWN",)
                    else "无法识别画面阶段，禁止任何交易"}

        # Any open clue panel/overlay covers the screen: never trade on it.
        if payload.get("panel"):
            if phase == "FINAL_BID":
                return self._blocked_final(f"线索面板遮挡({payload.get('panel')})：禁止交易")
            return {"phase": phase, "decision": None, "blocked": True,
                    "blocked_reason": f"线索面板遮挡({payload.get('panel')})"}

        if phase in ("CLUE_BUY", "CLUE_AUCTION"):
            ctx = self.agent.clue_context(
                st["round_num"], st["board"], st["clues"], spent=st["spent"],
                balance=balance, slots_left=payload.get("purchase_slots_left"),
            )
            if not st["clue_cards"]:
                return {"phase": phase, "decision": None, "blocked": False,
                        "note": "未解析到线索卡（视觉层 Phase 2）"}
            if phase == "CLUE_BUY":
                dec = self.agent.buy_decision(st["clue_cards"], ctx)
            else:
                dec = self.agent.auction_decision(st["clue_cards"], ctx)
            return {"phase": phase, "decision": None if dec is None else dec.to_public()}

        from .decision import FinalContext
        from .contract import validate_final_ticket
        from .models import VENUES
        posterior = self.agent.estimate(st["board"], st["clues"])
        ctx = FinalContext(
            round_num=st["round_num"], current_highest=st["current_highest"],
            next_legal_bid=None, remaining_bids=st["remaining_bids"],
            seconds_left=st["seconds_left"], balance=balance, spent=st["spent"],
            leading=st["leading"], ref_min=st["ref_min"], ref_max=st["ref_max"],
            competition_pressure=st["competition_pressure"], user_hard_cap=st["user_hard_cap"],
        )
        ticket: FinalTicket = self.agent.final_ticket(
            posterior, ctx,
            busy=bool(payload.get("busy", False)), stale=bool(payload.get("stale", False)),
        )
        ok, why = validate_final_ticket(ticket, VENUES[rules_entry], self.cfg.max_final_bid_cap)
        return {
            "phase": "FINAL_BID", "blocked": False, "posterior": posterior.to_public(),
            "ticket": ticket.to_public(), "contract_ok": ok, "contract_reason": why,
            "execute": ticket.action == "bid" and ok,
            "click": ({"x": payload.get("bid_button_x"), "y": payload.get("bid_button_y")}
                      if ticket.action == "bid" and ok else None),
        }
