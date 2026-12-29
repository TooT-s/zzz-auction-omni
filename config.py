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

    # ---------------------------------------------------------------- 线索与降级出价
    @property
    def clue_auto_buy(self) -> bool:
        """True = 每回合自动买一张最便宜的线索（信息投资，单向不可退）。"""
        return bool(self.get("clue_auto_buy", True))

    @clue_auto_buy.setter
    def clue_auto_buy(self, value: bool) -> None:
        self.update("clue_auto_buy", bool(value))

    @property
    def clue_max_price(self) -> int:
        """单条线索的价格硬上限。大众场线索 6,000 左右，30,000 已很宽松。"""
        return int(self.get("clue_max_price", 30_000))

    @clue_max_price.setter
    def clue_max_price(self, value: int) -> None:
        self.update("clue_max_price", int(value))

    @property
    def allow_degraded_bid(self) -> bool:
        """True = 引擎低置信 hold 时，按估值下沿打折出价（否则整局看牌不出手）。"""
        return bool(self.get("allow_degraded_bid", True))

    @allow_degraded_bid.setter
    def allow_degraded_bid(self, value: bool) -> None:
        self.update("allow_degraded_bid", bool(value))

    @property
    def balance_backoff_blocks_buy(self) -> bool:
        """余额读不到时是否连线索也不买（旧口径）。

        默认 False：买线索本身有单卡上限 + 本局累计上限两道封顶，不该被一次 OCR
        失败整段冻住（真机 62 条 clue_none 就死在那个口径上）。出价（FINAL_BID /
        CLUE_AUCTION）始终受余额保护，与这个开关无关。
        """
        return bool(self.get("balance_backoff_blocks_buy", False))

    @balance_backoff_blocks_buy.setter
    def balance_backoff_blocks_buy(self, value: bool) -> None:
        self.update("balance_backoff_blocks_buy", bool(value))

    @property
    def degraded_bid_ratio(self) -> float:
        """降级出价的折扣系数：出价上限 = 估值下沿 × 该系数 − 已花成本。"""
        try:
            value = float(self.get("degraded_bid_ratio", 0.85))
        except (TypeError, ValueError):
            return 0.85
        return max(0.1, min(1.0, value))

    @degraded_bid_ratio.setter
    def degraded_bid_ratio(self, value: float) -> None:
        self.update("degraded_bid_ratio", float(value))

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

    @property
    def board_rows(self) -> int:
        """盘面网格行数（不同场次/版本会变，所以做成配置而不是常量）。"""
        # 上限必须 ≥ const.AUCTION_BOARD_ROWS(10)：早前钳在 8，于是拍卖大亨的
        # 10×12 盘面**永远解析不出来**（一直是 3×4 选格界面的网格去盖盘面），
        # 这是 `cells=0` 的根因之一。上限改为 12，兼容选格界面与盘面两种布局。
        return max(1, min(12, int(self.get("board_rows", const.BOARD_ROWS))))

    @property
    def board_cols(self) -> int:
        return max(1, min(14, int(self.get("board_cols", const.BOARD_COLS))))

    # ---------------------------------------------------------------- 大厅自动化
    @property
    def auto_enter_room(self) -> bool:
        """自动选房并进入。默认关闭：进错房间会白耗时间，先让人看过一轮再开。"""
        return bool(self.get("auto_enter_room", False))

    @auto_enter_room.setter
    def auto_enter_room(self, value: bool) -> None:
        self.update("auto_enter_room", bool(value))

    @property
    def auto_match(self) -> bool:
        """大厅里自动「选角色 → 选场次 → 点匹配」。

        默认关闭：这三个动作都会改动排位状态（尤其匹配会花门票），
        先让人看过一轮 ``lobby_step`` 日志确认判定对了再打开。
        打开后角色只在匹配**之前**切，进入对局不再碰选人界面。
        """
        return bool(self.get("auto_match", False))

    @auto_match.setter
    def auto_match(self, value: bool) -> None:
        self.update("auto_match", bool(value))

    @property
    def min_room_margin(self) -> int:
        """选房的最小期望毛利下界；算不出正数就不进（默认 0 = 只要不为负）。"""
        return int(self.get("min_room_margin", 0))

    @property
    def room_unit_value(self) -> int:
        """一"格已揭示物"的中位价值，用于把可见下界换算成硬币。"""
        return max(0, int(self.get("room_unit_value", 120_000)))

    # ---------------------------------------------------------------- 观测与恢复
    @property
    def frame_gate_enabled(self) -> bool:
        """帧差门控：画面没变就跳过决策。默认开，省 OCR 与 CPU。"""
        return bool(self.get("frame_gate_enabled", True))

    @property
    def auto_recovery(self) -> bool:
        """按恢复动作自动点击（关弹窗等）。默认关：坐标未标定时乱点比不点更糟。"""
        return bool(self.get("auto_recovery", False))

    @property
    def stuck_seconds_limit(self) -> float:
        """同一阶段停留超过这么多秒就判"卡住"，交给恢复导航处理。"""
        return float(self.get("stuck_seconds_limit", 45.0))

    @property
    def latency_budget_ms(self) -> float:
        """单轮（截图→OCR→决策→点击）的时延预算，毫秒。

        这个数只用于 ``perf`` 事件的 ok/warn/over 判定与告警，**不参与交易决策**：
        慢一帧不等于该弃牌。设成 0 表示不判（全记 ok）。
        """
        try:
            return max(0.0, float(self.get("latency_budget_ms", 1000.0)))
        except (TypeError, ValueError):
            return 1000.0

    @property
    def final_style(self) -> str:
        """终拍风格：insurance（最低一口）/ cover（一口到顶）/ gradual（阶梯）。"""
        value = str(self.get("final_style", "gradual"))
        return value if value in ("insurance", "cover", "gradual") else "gradual"

    @property
    def arbitrate_final(self) -> bool:
        """双源仲裁：插件按估值上下界独立算一版出价，与引擎取小。默认开。"""
        return bool(self.get("arbitrate_final", True))

    @property
    def use_price_model(self) -> bool:
        """终拍前跑一次盒值分布，把「这一手有多少概率是赚的」写进日志。默认开（只记录、不否决）。"""
        return bool(self.get("use_price_model", True))

    @property
    def common_value_shrinkage(self) -> float:
        """§5.2 共同价值收缩强度：``E[V|win] ≈ mean − k·σ``。默认 0 = 不收缩。

        默认 0 的理由与 ``min_win_prob`` 相同：赢诅咒的 k 是个**待标定**参数，
        在没有「我方出价 vs 真实箱值」的实测之前，它没有资格压低每一手目标价。
        设成 0.25 会按预测分布的 1/4 个 σ 收紧上限，日志里能直接看到差额。
        """
        try:
            return max(0.0, min(2.0, float(self.get("common_value_shrinkage", 0.0))))
        except (TypeError, ValueError):
            return 0.0

    @property
    def min_win_prob(self) -> float:
        """否决门槛：`P(盒值 ≥ 出价)` 低于它就不出这一手。默认 0 = 不否决。

        默认 0 是有意的：分布模型只用「格子数 + 已见价值」这种粗粒度输入，
        在真机标定与后验命中率攒够之前，它没有资格拦一手出价。
        """
        try:
            value = float(self.get("min_win_prob", 0.0))
        except (TypeError, ValueError):
            return 0.0
        return min(1.0, max(0.0, value))

    @property
    def bid_optimizer(self) -> bool:
        """期望收益出价：在 `[底价, 走开价]` 上最大化 `P_win·(E[V] − b)`。默认开，只降不升。"""
        return bool(self.get("bid_optimizer", True))

    @property
    def bid_optimizer_min_profit(self) -> float:
        """期望收益门槛：算出来低于它就这一手不出。默认 0（有正期望就出）。"""
        try:
            return max(0.0, float(self.get("bid_optimizer_min_profit", 0.0)))
        except (TypeError, ValueError):
            return 0.0

    @property
    def timing_gate(self) -> bool:
        """出手时机闸门（设计稿 §5.5）。**默认关**：倒计时读数在真局里还没标定。

        打开后：``seconds_left`` 仍比 ``latency_buffer_s + timing_epsilon_s`` 宽时，
        这一轮不出手，留给下一轮重评（guard 保证同一价格不会被点两次）。
        读不到倒计时一律放行——宁可早出手，也不要因为 OCR 没读到数字而错过整局。
        """
        return bool(self.get("timing_gate", False))

    @property
    def latency_buffer_s(self) -> float:
        """从"决定出价"到"点击生效"的保守延迟估计（秒）。默认 0.35。"""
        try:
            return max(0.0, float(self.get("latency_buffer_s", 0.35)))
        except (TypeError, ValueError):
            return 0.35

    @property
    def timing_epsilon_s(self) -> float:
        """贴着倒计时末尾出手的余量（秒）。默认 0.15。"""
        try:
            return max(0.0, float(self.get("timing_epsilon_s", 0.15)))
        except (TypeError, ValueError):
            return 0.15

    @property
    def guardrail(self) -> bool:
        """五道硬护栏（上限 / 最大亏损 / 置信度 / 超价惩罚 / 估值下界）。默认关。"""
        return bool(self.get("guardrail", False))

    @property
    def max_loss_ratio(self) -> float:
        """R2 单局最大亏损占银行的比例。默认 5%。"""
        try:
            return min(1.0, max(0.0, float(self.get("max_loss_ratio", 0.05))))
        except (TypeError, ValueError):
            return 0.05

    @property
    def min_confidence(self) -> float:
        """R3 感知置信度门槛。默认 0 = 不启用（`parse_confidence` 还没有标定）。"""
        try:
            return min(1.0, max(0.0, float(self.get("min_confidence", 0.0))))
        except (TypeError, ValueError):
            return 0.0

    @property
    def premium_weight(self) -> float:
        """R4 超价惩罚权重：`bid - P50` 的部分按这个倍数计入成本。默认 0 = 关闭。

        建议 1.25：游戏里后三名能分走溢价，超价对赢家是纯亏，按 1.25 倍计入是保守估计。
        """
        try:
            return max(0.0, float(self.get("premium_weight", 0.0)))
        except (TypeError, ValueError):
            return 0.0

    @property
    def value_floor_margin(self) -> float:
        """R5 估值下界的安全边际：要求"能证明的最低箱值" ≥ 出价 × (1 + 本值)。

        默认 0 = 关闭。建议 0.10：离线回放（docs/08）显示，"按分布出价、对手按实值出价"
        时赢下来的永远是"实值低于出价"的那一侧，赢时毛利恒负；只有在能证明下界已经高于
        出价 10% 时出手，才把方向反过来。
        """
        try:
            return min(1.0, max(0.0, float(self.get("value_floor_margin", 0.0))))
        except (TypeError, ValueError):
            return 0.0

    @property
    def use_engine(self) -> bool:
        """把重算+决策交给插件之外的一个进程（stdio JSON 行）。默认关。

        关着的理由不是它不好，是"多一个会崩的东西就要多一份降级"——默认路径已经
        能在本进程里算完；打开它的人应该知道自己要的是什么（更重的模型、Rust 算子）。
        """
        return bool(self.get("use_engine", False))

    @property
    def engine_command(self) -> str:
        """外部算子的可执行文件/命令。留空则用当前解释器跑 `auction_omni.engine_worker`。"""
        return str(self.get("engine_command", "") or "")

    # ---------------------------------------------------------------- 引擎映射
    def to_omni(self) -> OmniConfig:
        cfg = OmniConfig(
            venue=const.to_engine_venue(self.arena),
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
