"""AuctionAgent: decision facade shared by the simulator and OneDragon adapter."""
from __future__ import annotations

from typing import Optional

from .catalog import Catalog
from .clues import ClueAdvisor, ClueContext, build_clue_context
from .config import OmniConfig
from .decision import DecisionEngine, FinalContext
from .models import BoardItem, Clue, ClueCard, ClueDecision, FinalTicket, Posterior
from .valuation import ValuationEngine, ValuationRequest


class AuctionAgent:
    def __init__(self, cfg: OmniConfig, engine: Optional[ValuationEngine] = None,
                 catalog: Optional[Catalog] = None) -> None:
        self.cfg = cfg.validate()
        self.engine = engine or ValuationEngine(catalog)
        self.clue_advisor = ClueAdvisor()
        self.decision_engine = DecisionEngine()

    # ------------------------------------------------------------------ clues
    def clue_context(self, round_num: int, board: list[BoardItem], clues: list[Clue],
                     *, spent: int = 0, balance: Optional[int] = None,
                     slots_left: Optional[int] = None, entry_fee: int = 0) -> ClueContext:
        ctx = build_clue_context(
            round_num=round_num, clues=clues,
            board_qualities=[b.quality for b in board], agent=self.cfg.agent,
            spent=spent, balance=balance, entry_fee=entry_fee,
        )
        ctx.purchase_slots_left = slots_left
        return ctx

    def buy_decision(self, cards: list[ClueCard], ctx: ClueContext) -> Optional[ClueDecision]:
        # Non-smart modes deliberately spend zero on clues (LS-plan semantics):
        # pure_dividend / floor_arbitrage / public_snipe all skip clue phases.
        if self.cfg.strategy in ("pure_dividend", "floor_arbitrage", "public_snipe"):
            return None
        return self.clue_advisor.select_buy(cards, ctx, self.cfg)

    def auction_decision(self, cards: list[ClueCard], ctx: ClueContext) -> ClueDecision:
        if self.cfg.strategy in ("pure_dividend", "floor_arbitrage", "public_snipe"):
            return ClueDecision("skip", None, None, 0, 0.0, 0.0, 0.0, "该策略线索阶段零花费跳过")
        return self.clue_advisor.decide_auction(cards, ctx, self.cfg)

    # ------------------------------------------------------------------ valuation
    def estimate(self, board: list[BoardItem], clues: list[Clue], *,
                 seed: Optional[int] = None, venue: Optional[str] = None) -> Posterior:
        return self.engine.estimate(ValuationRequest(
            venue=venue or self.cfg.venue, board=board, clues=clues,
            sims=self.cfg.sims, seed=seed, prior_set=self.cfg.prior_set,
        ))

    # ------------------------------------------------------------------ final auction
    def final_ticket(self, posterior: Optional[Posterior], ctx: FinalContext, *,
                     busy: bool = False, stale: bool = False,
                     provisional: bool = False) -> FinalTicket:
        return self.decision_engine.decide_final(
            self.cfg, posterior, ctx, busy=busy, stale=stale, provisional=provisional,
        )

    def early_rush_allowed(self, posterior: Optional[Posterior], ctx: FinalContext, early_fee: int) -> tuple[bool, str]:
        return self.decision_engine.early_rush_allowed(self.cfg, posterior, ctx, early_fee)
