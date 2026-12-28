"""zzz-auction-omni: integrated auto-play assistant for ZZZ Auction Tycoon."""
from .config import OmniConfig, RiskProfile, StrategyMode
from .agent import AuctionAgent
from .valuation import ValuationEngine, ValuationRequest
from .ledger import Ledger, compute_dividend
from .market import MarketMonitor

__version__ = "0.1.0"
__all__ = [
    "OmniConfig", "RiskProfile", "StrategyMode", "AuctionAgent",
    "ValuationEngine", "ValuationRequest", "Ledger", "compute_dividend", "MarketMonitor",
]
