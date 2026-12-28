"""一条龙配置：场次/策略/风控 + 执行与桥的安全开关。

设计约束（来自 LS-plan 1.1.0 契约）：
  * 风控档只影响终拍风险厌恶（目标胜率 / CVaR λ），不得在 AFK 侧再乘系数；
  * 用户硬上限 ``user_hard_cap`` 是唯一可以压过模型上限的量；
  * 默认 ``dry_run=True``：只观测与记账，不点击任何按钮。
"""
from __future__ import annotations

from enum import Enum

from one_dragon.base.config.config_item import ConfigItem
from one_dragon.base.operation.application.application_config import ApplicationConfig

from . import const
from .engine.config import OmniConfig


class ArenaEnum(Enum):
    PUBLIC = ConfigItem("大众场（0 门票 · 低风险练手）", "public")
    UPSTART = ConfigItem("新贵场（5 万门票 · 主战场）", "upstart")
    TYCOON = ConfigItem("富豪场（10 万门票 · 高波动）", "tycoon")


class StrategyEnum(Enum):
    SMART = ConfigItem("智能闭环（后验驱动 · 推荐）", "smart")
    PUBLIC_SNIPE = ConfigItem("大众场跟拍收手（20 万 + ref_min 保底）", "public_snipe")
    PURE_DIVIDEND = ConfigItem("纯挂机不出价（吃分红）", "pure_dividend")
    FLOOR_ARBITRAGE = ConfigItem("只捡漏（低于 ref_min 才出价）", "floor_arbitrage")
    PRESSURE = ConfigItem("富豪场压分（妮可 310 万硬顶）", "pressure")


class RiskEnum(Enum):
    CONSERVATIVE = ConfigItem("稳健（目标胜率 75%）", "conservative")
    BALANCED = ConfigItem("均衡（目标胜率 65% · 默认）", "balanced")
    AGGRESSIVE = ConfigItem("积极（目标胜率 55%）", "aggressive")


class AgentEnum(Enum):
    GENERAL = ConfigItem("通用", "general")
    YESHUNGUANG = ConfigItem("叶瞬光（品类揭示）", "yeshunguang")
    MIYABI = ConfigItem("星见雅（逐级揭示）", "miyabi")


class TargetMatchesEnum(Enum):
    M_3 = ConfigItem("3 局", 3)
    M_5 = ConfigItem("5 局", 5)
    M_10 = ConfigItem("10 局", 10)
    M_20 = ConfigItem("20 局", 20)
    UNLIMITED = ConfigItem("无限挂机（手动停止）", 0)


class AuctionOmniConfig(ApplicationConfig):
    """按账号实例与运行组隔离保存（config/ 下）。"""

    def __init__(self, instance_idx: int, group_id: str) -> None:
        ApplicationConfig.__init__(self, app_id=const.APP_ID, instance_idx=instance_idx, group_id=group_id)

    # ---------------------------------------------------------------- 场次与策略
    @property
    def arena(self) -> str:
        return const.canonical_arena(self.get("arena", ArenaEnum.UPSTART.value.value))

    @arena.setter
    def arena(self, value: str) -> None:
        self.update("arena", const.canonical_arena(value))

    @property
    def strategy(self) -> str:
        return str(self.get("strategy", StrategyEnum.SMART.value.value))

    @strategy.setter
    def strategy(self, value: str) -> None:
        self.update("strategy", str(value))

    @property
    def risk_profile(self) -> str:
        return str(self.get("risk_profile", RiskEnum.BALANCED.value.value))

    @risk_profile.setter
    def risk_profile(self, value: str) -> None:
        self.update("risk_profile", str(value))

    @property
    def agent(self) -> str:
        return str(self.get("agent", AgentEnum.YESHUNGUANG.value.value))

    @agent.setter
    def agent(self, value: str) -> None:
        self.update("agent", str(value))

    @property
    def target_matches(self) -> int:
        return int(self.get("target_matches", TargetMatchesEnum.M_10.value.value))

    @target_matches.setter
    def target_matches(self, value: int) -> None:
        self.update("target_matches", int(value))

    @property
    def prior_set(self) -> str:
        return str(self.get("prior_set", "cautious"))

    # ---------------------------------------------------------------- 执行安全
    @property
    def dry_run(self) -> bool:
        """True = 只观测/记账，不点击（默认）。"""
        return bool(self.get("dry_run", True))

    @dry_run.setter
    def dry_run(self, value: bool) -> None:
        self.update("dry_run", bool(value))

    @property
    def allow_confirm_dialog(self) -> bool:
        """允许点击出价确认弹窗（否则只点出价、不确认）。"""
        return bool(self.get("allow_confirm_dialog", False))

    @property
    def click_cooldown_sec(self) -> float:
        return float(self.get("click_cooldown_sec", 0.35))

    @property
    def max_attempts_per_action(self) -> int:
        return int(self.get("max_attempts_per_action", 3))

    @property
    def verification_required(self) -> bool:
        """点击前必须用新截图复核价格（默认开，禁止关）。"""
        return True

    # ---------------------------------------------------------------- 资金
    @property
    def max_final_bid_cap(self) -> int:
        """用户硬上限；0 = 不额外限制（仅靠模型上限）。"""
        return int(self.get("max_final_bid_cap", 0))

    @max_final_bid_cap.setter
    def max_final_bid_cap(self, value: int) -> None:
        self.update("max_final_bid_cap", max(0, int(value)))

    @property
    def max_total_loss(self) -> int:
        """累计净亏损熔断；0 = 关闭。"""
        return int(self.get("max_total_loss", 0))

    @property
    def min_profit(self) -> int:
        return int(self.get("min_profit", 0))

    # ---------------------------------------------------------------- 桥与看板
    @property
    def bridge_enabled(self) -> bool:
        return bool(self.get("bridge_enabled", True))

    @property
    def bridge_port(self) -> int:
        return int(self.get("bridge_port", const.BRIDGE_DEFAULT_PORT))

    @property
    def dashboard_enabled(self) -> bool:
        return bool(self.get("dashboard_enabled", True))

    @property
    def dashboard_port(self) -> int:
        return int(self.get("dashboard_port", const.DASHBOARD_DEFAULT_PORT))

    # ---------------------------------------------------------------- 引擎映射
    def to_omni(self) -> OmniConfig:
        cfg = OmniConfig(
            venue=self.arena,
            strategy=self.strategy,
            risk=self.risk_profile,
            agent=self.agent,
            prior_set=self.prior_set,
            target_matches=self.target_matches,
            max_final_bid_cap=self.max_final_bid_cap,
            max_total_loss=self.max_total_loss,
            min_profit=self.min_profit,
            click_cooldown_sec=self.click_cooldown_sec,
            max_attempts_per_action=self.max_attempts_per_action,
        )
        return cfg.validate()
