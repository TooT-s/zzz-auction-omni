"""Configuration, risk profile mapping and venue priors.

Risk profiles only change the risk-aversion parameter (target win probability);
they never change the valuation itself and never add a second cap multiplier
on the execution side.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Optional


class RiskProfile(str, Enum):
    CONSERVATIVE = "conservative"
    BALANCED = "balanced"
    AGGRESSIVE = "aggressive"


class StrategyMode(str, Enum):
    SMART = "smart"                       # posterior-driven closed loop
    PUBLIC_SNIPE = "public_snipe"         # Dazhong: follow up to threshold + ref_min floor
    PURE_DIVIDEND = "pure_dividend"       # never bid, farm dividends / round rewards
    FLOOR_ARBITRAGE = "floor_arbitrage"   # only bid under displayed absolute ref_min
    PRESSURE = "pressure"                 # Fuhao: Nicole pressure mode, hard cap 3.1M


class Agent(str, Enum):
    GENERAL = "general"
    YESHUNGUANG = "yeshunguang"  # 品类揭示
    MIYABI = "miyabi"            # 逐级揭示


RISK_TARGET_WIN_PROB: dict[str, float] = {
    "conservative": 0.75,
    "balanced": 0.65,
    "aggressive": 0.55,
}

#: 引擎内部统一用 dazhong / xingui / fuhao（LS-plan 契约的词），
#: 但插件侧（``const.canonical_arena``）用的是 public / upstart / tycoon。
#: 两套都认，进来就归一——否则上层的 ``arena: upstart`` 会在这一层被判非法。
VENUE_ALIASES: dict[str, str] = {
    "dazhong": "dazhong", "public": "dazhong", "standard": "dazhong",
    "大众": "dazhong", "大众场": "dazhong",
    "xingui": "xingui", "upstart": "xingui", "新贵": "xingui", "新贵场": "xingui",
    "fuhao": "fuhao", "tycoon": "fuhao", "rich": "fuhao",
    "富豪": "fuhao", "富豪场": "fuhao",
}


def canonical_venue(value: object) -> Optional[str]:
    """把任意场次写法归一为 dazhong / xingui / fuhao；认不出返回 None。"""
    key = str(value or "").strip().lower()
    return VENUE_ALIASES.get(key)

# Mean-CVaR lambda from the LS-plan contract. Informational here; the cap rule
# uses the quantile equivalent so that the profile maps to one number.
RISK_CVAR_LAMBDA: dict[str, float] = {
    "conservative": 0.35,
    "balanced": 0.18,
    "aggressive": 0.06,
}

# Venue total rank-count ceilings (defensive sanity bounds, from LLsetnow LP caps)
VENUE_RANK_COUNT_CAPS: dict[str, dict[str, int]] = {
    "dazhong": {"Z": 1, "S": 3, "ZS": 3, "A": 10, "ALL": 48},
    "xingui": {"Z": 4, "S": 14, "ZS": 15, "A": 26, "ALL": 50},
    "fuhao": {"Z": 6, "S": 18, "ZS": 20, "A": 26, "ALL": 50},
}

# ---------------------------------------------------------------------------
# Priors.
#   cautious: cautious233/zzz-auction-predictor VENUE_PROFILES (v0.2.2)
#   zzzgg:    ArticulusTemporis newrich prior (ZZZGG 84-match stats)
# Both share the same Fuhao prior (kinggod post-patch 705 items).
# Z=0.0 in dazhong is kept but smoothed to 1e-6 inside the engine.
# ---------------------------------------------------------------------------
_PRIOR_CAUTIOUS: dict[str, dict[str, Any]] = {
    "fuhao": {"tier_probs": {"C": 0.130, "B": 0.128, "A": 0.373, "S": 0.326, "Z": 0.043}, "alpha": 0.14},
    "xingui": {"tier_probs": {"C": 0.440, "B": 0.360, "A": 0.160, "S": 0.035, "Z": 0.005}, "alpha": 0.65},
    "dazhong": {"tier_probs": {"C": 0.620, "B": 0.280, "A": 0.090, "S": 0.010, "Z": 0.000}, "alpha": 0.65},
}

_PRIOR_ZZZGG: dict[str, dict[str, Any]] = {
    "fuhao": dict(_PRIOR_CAUTIOUS["fuhao"]),
    "xingui": {"tier_probs": {"C": 0.252, "B": 0.281, "A": 0.310, "S": 0.148, "Z": 0.008}, "alpha": 0.65},
    "dazhong": dict(_PRIOR_CAUTIOUS["dazhong"]),
}

PRIOR_SETS: dict[str, dict[str, dict[str, Any]]] = {
    "cautious": _PRIOR_CAUTIOUS,
    "zzzgg": _PRIOR_ZZZGG,
}


def get_prior(venue: str, prior_set: str = "cautious") -> dict[str, Any]:
    priors = PRIOR_SETS.get(prior_set, PRIOR_SETS["cautious"])
    return priors.get(venue, priors["xingui"])


@dataclass
class OmniConfig:
    # selection
    venue: str = "xingui"                 # dazhong | xingui | fuhao
    strategy: str = "smart"
    risk: str = "balanced"
    agent: str = "general"                # general | yeshunguang | miyabi
    prior_set: str = "cautious"           # cautious | zzzgg
    target_matches: int = 0               # 0 = infinite
    sims: int = 3000
    seed: Optional[int] = None

    # valuation / profit floor
    min_profit: int = 0                   # extra minimum expected net profit (0 = rely on the risk quantile)

    # global safety
    max_total_loss: int = 0               # 0 = disabled; stop when cumulative net <= -max_total_loss
    max_final_bid_cap: int = 0            # 0 = no extra user hard cap
    max_consecutive_failures: int = 5

    # clue policy (LLsetnow RL thresholds + market price-per-score ceilings)
    clue_price_per_score: float = 6000.0
    auction_price_per_score: float = 10000.0
    buy_min_score_early: float = 3.0
    buy_min_score_late: float = 4.0
    auction_min_score_early: float = 5.0
    auction_min_score_late: float = 6.0
    auction_mult_low: int = 3
    auction_mult_mid: int = 5
    auction_mult_high: int = 6
    auction_mult_high_score: float = 12.0
    info_saturation_step: float = 0.35
    round_decay: float = 0.90
    max_clue_buy_cost: int = 0            # per card, 0 = no extra cap
    max_clue_auction_cost: int = 0
    max_match_clue_spend: int = 0         # per match, 0 = no extra cap

    # final auction dynamic timing (LLsetnow final_rl)
    start_bid_sec: int = 5
    snipe_sec: int = 4
    snipe_margin_ratio: float = 0.28
    snipe_jump_steps: int = 2
    late_guard_ratio: float = 0.97
    bait_enabled: bool = False
    bait_max_ratio: float = 0.78
    bait_min_remaining_bids: int = 4
    bait_aggression_ratio: float = 0.70

    # mode parameters
    public_bid_cap: int = 200_000
    floor_boost_ref_min: bool = True
    pressure_cap: int = 3_100_000
    pressure_balance_min: int = 3_200_000
    pressure_balance_max: int = 3_500_000

    # execution guards
    enable_early_rush: bool = False       # early-auction rush is opt-in (high fee risk)
    decision_ttl_sec: float = 3.0         # stale decisions must never trade
    click_cooldown_sec: float = 0.35
    max_attempts_per_action: int = 3
    competition_cap_penalty: float = 0.08  # cap *= (1 - penalty * pressure)

    def validate(self) -> "OmniConfig":
        venue = canonical_venue(self.venue)
        if venue is None:
            raise ValueError(
                f"unknown venue: {self.venue}"
                "（可用 dazhong/xingui/fuhao，或 public/upstart/tycoon）"
            )
        self.venue = venue
        if self.strategy not in {m.value for m in StrategyMode}:
            raise ValueError(f"unknown strategy: {self.strategy}")
        if self.risk not in {r.value for r in RiskProfile}:
            raise ValueError(f"unknown risk: {self.risk}")
        if self.agent not in {a.value for a in Agent}:
            raise ValueError(f"unknown agent: {self.agent}")
        if self.prior_set not in PRIOR_SETS:
            raise ValueError(f"unknown prior_set: {self.prior_set}")
        if self.sims < 100:
            raise ValueError("sims must be >= 100")
        return self

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OmniConfig":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in (data or {}).items() if k in known}).validate()

    @property
    def target_win_prob(self) -> float:
        return RISK_TARGET_WIN_PROB[self.risk]

    @property
    def cvar_lambda(self) -> float:
        return RISK_CVAR_LAMBDA[self.risk]


DEFAULT_CONFIG = OmniConfig()
