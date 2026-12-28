"""Risk governor: stop-loss, pressure-mode asset guard, consecutive-failure halt."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .config import OmniConfig
from .models import VENUES


@dataclass
class RiskState:
    consecutive_failures: int = 0
    halted: bool = False
    halt_reason: str = ""
    fault_counts: dict[str, int] = field(default_factory=dict)


class RiskGovernor:
    def __init__(self, cfg: OmniConfig) -> None:
        self.cfg = cfg
        self.state = RiskState()

    # -- match-level entry check ------------------------------------------------
    def can_start_match(
        self,
        matches_done: int,
        total_net: int,
        balance: Optional[int] = None,
        venue: Optional[str] = None,
    ) -> tuple[bool, str]:
        cfg = self.cfg
        if self.state.halted:
            return False, self.state.halt_reason or "已熔断停机"
        if cfg.target_matches > 0 and matches_done >= cfg.target_matches:
            return False, f"已达到目标局数 {cfg.target_matches}"
        if cfg.max_total_loss > 0 and total_net <= -abs(cfg.max_total_loss):
            self.halt(f"累计净亏损 {total_net:,} 达到止损上限 -{cfg.max_total_loss:,}")
            return False, self.state.halt_reason
        if cfg.strategy == "pressure":
            if balance is None:
                return False, "压分模式缺少余额读数，拒绝匹配"
            if not (cfg.pressure_balance_min <= balance <= cfg.pressure_balance_max):
                return False, (
                    f"资产安全阀：余额 {balance:,} 不在 {cfg.pressure_balance_min:,}~"
                    f"{cfg.pressure_balance_max:,} 区间，停止匹配"
                )
        v = venue or cfg.venue
        rules = VENUES[v]
        if balance is not None and balance < rules.entry_fee:
            return False, f"余额 {balance:,} 不足以支付入场费 {rules.entry_fee:,}"
        return True, "ok"

    # -- fault accounting ---------------------------------------------------------
    def on_fault(self, kind: str) -> None:
        self.state.consecutive_failures += 1
        self.state.fault_counts[kind] = self.state.fault_counts.get(kind, 0) + 1
        if self.state.consecutive_failures >= max(1, self.cfg.max_consecutive_failures):
            self.halt(f"连续失败 {self.state.consecutive_failures} 次（最近：{kind}），熔断停机")

    def on_success(self) -> None:
        self.state.consecutive_failures = 0

    def halt(self, reason: str) -> None:
        self.state.halted = True
        self.state.halt_reason = reason

    def reset(self) -> None:
        self.state = RiskState()

    @property
    def halted(self) -> bool:
        return self.state.halted
