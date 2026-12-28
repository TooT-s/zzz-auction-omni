"""策略层：角色选择（M0）、策略融合（M5）、降级规则（M6）、出价时机（5.5）。

本模块只做纯函数计算，不碰 OCR、不碰点击、不碰网络——这样它能在没有游戏、
没有引擎、没有 GUI 的地方被单元测试钉死。它对应
``CA-EBEP-拍卖大亨决策系统设计`` 里的 M0 / M5 / M6 与 §5.5。

两处必须诚实标注的**未标定**先验：

* ``BASE_SCORE``：各角色在没有任何 matchup 矩阵时的先验强弱，只由设计文档
  的默认策略表（§M0「默认策略」）推出来，没有实测数据支撑；
* ``ruin_probability``：破产概率的闭式占位，只随"资金 ÷ 入场费"单调下降。

两者都留在参数位：有了模拟器或实盘统计，传 ``matchup`` / ``base_scores`` 覆盖即可，
不要在调用处复制一份"看起来更真"的常数。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import const

__all__ = [
    "CHARACTERS",
    "DEFAULT_PROFILES",
    "BASE_SCORE",
    "ENTRY_FEE",
    "LobbyContext",
    "CharacterChoice",
    "DegradeVerdict",
    "DegradeAction",
    "choose_character",
    "parse_characters",
    "ruin_probability",
    "blend_bids",
    "degrade",
    "should_fire",
]

#: 设计文档 §4.3 出现过的角色。顺序即"没有 matchup 时"的前端展示顺序。
CHARACTERS: tuple[str, ...] = ("雅", "小光", "卡芙卡", "南宫", "挽昼", "蕾米", "妮可")

#: §M0 的策略画像：防守（雅）/ 价值（小光、挽昼）/ 激进（卡芙卡、南宫）/ 均衡（蕾米、妮可）。
DEFAULT_PROFILES: dict[str, str] = {
    "雅": "defensive",
    "小光": "value",
    "卡芙卡": "aggressive",
    "南宫": "aggressive",
    "挽昼": "value",
    "蕾米": "balanced",
    "妮可": "balanced",
}

#: **未标定**先验：由默认策略表（雅在低资金场、小光在高资金场是首选）反推的强弱序。
BASE_SCORE: dict[str, float] = {
    "小光": 1.05,
    "雅": 1.00,
    "卡芙卡": 0.98,
    "南宫": 0.97,
    "挽昼": 0.96,
    "蕾米": 0.95,
    "妮可": 0.94,
}

#: 场次 → 入场费。**从 const 借，不另抄一份**：两处数字不同步时，
#: 破产概率会按错误的入场费惩罚角色选择，而日志看不出这个错。
ENTRY_FEE: dict[str, int] = const.ARENA_ENTRY_FEES


@dataclass(frozen=True)
class LobbyContext:
    """选角色时能看到的全部信息。缺的字段留 ``None``/空，不要猜。"""

    venue: str = "upstart"          # 场次键与 const.canonical_arena 同口径
    bankroll: float = 0.0
    opponent_characters: tuple[str, ...] = ()
    risk_budget: float = 0.05          # 单局最大可接受亏损（占银行比例）


@dataclass(frozen=True)
class CharacterChoice:
    character: str
    strategy_profile: str
    score: float
    expected_profit: float
    rationale: str
    fallbacks: tuple[str, ...] = field(default=())

    def as_payload(self) -> dict[str, object]:
        return {
            "character": self.character,
            "profile": self.strategy_profile,
            "score": round(self.score, 4),
            "expected_profit": self.expected_profit,
            "rationale": self.rationale,
            "fallbacks": list(self.fallbacks),
        }


def ruin_probability(venue: str, bankroll: float) -> float:
    """破产概率的闭式占位（未标定）。

    形式只为满足一条硬约束：**资金 ÷ 入场费越低，破产概率越高，且恒在 [0, 1]**。
    ``0.02 / 比例`` 的 0.02 是量纲常数，不来自任何实测；有实盘统计后直接替换本函数。
    入场费为 0 的场次（``public``）视为无破产风险。
    """
    fee = ENTRY_FEE.get(venue)
    if not fee or fee <= 0:
        return 0.0
    try:
        ratio = float(bankroll) / float(fee)
    except (TypeError, ValueError, ZeroDivisionError):  # pragma: no cover - 防御
        return 1.0
    if ratio <= 0:
        return 1.0
    return max(0.0, min(1.0, 0.02 / ratio))


def choose_character(
    ctx: LobbyContext,
    matchup: dict[str, float] | None = None,
    base_scores: dict[str, float] | None = None,
) -> CharacterChoice:
    """M0：按「基础收益 × 同质化折扣 − 风险罚」选角色。

    ``matchup`` 传 ``{角色: 该场次期望收益}``；不给时用 :data:`BASE_SCORE` 当基础分
    （此时 ``expected_profit`` 为 0，调用方不得把它当钱看）。
    """
    scores = {name: float(value) for name, value in (base_scores or BASE_SCORE).items()}
    expected: dict[str, float] = dict(matchup or {})
    dup_counts: dict[str, int] = {}
    for name in ctx.opponent_characters:
        dup_counts[name] = dup_counts.get(name, 0) + 1

    ranked: list[tuple[float, str]] = []
    for name, base in scores.items():
        dup = 1.0 - 0.25 * dup_counts.get(name, 0)
        risk = ruin_probability(ctx.venue, ctx.bankroll)
        score = base * dup - 2.0 * max(0.0, risk - 0.01)
        ranked.append((score, name))
    ranked.sort(key=lambda item: (-item[0], CHARACTERS.index(item[1]) if item[1] in CHARACTERS else 99))

    best_score, best = ranked[0]
    dup_best = dup_counts.get(best, 0)
    rationale = (
        f"venue={ctx.venue} base={scores.get(best, 0):.2f} dup={1.0 - 0.25 * dup_best:.2f} "
        f"ruin={ruin_probability(ctx.venue, ctx.bankroll):.3f}"
    )
    return CharacterChoice(
        character=best,
        strategy_profile=DEFAULT_PROFILES.get(best, "balanced"),
        score=best_score,
        expected_profit=float(expected.get(best, 0.0)),
        rationale=rationale,
        fallbacks=tuple(name for _, name in ranked[1:3]),
    )


def blend_bids(
    equilibrium_bid: float,
    best_response_bid: float,
    theta_confidence: float = 0.0,
    exploit_weight: float = 0.5,
) -> float:
    """M5 的融合公式，落到"出价金额"而不是动作分布。

    ``w_br = confidence(θ̂) · exploit_weight``，``w_eq = 1 - w_br``；
    两个出价都按非负处理，结果再夹到 ``[min, max]`` 之间，保证融合不会越过两端。
    """
    lo = max(0.0, min(equilibrium_bid, best_response_bid))
    hi = max(0.0, max(equilibrium_bid, best_response_bid))
    w_br = max(0.0, min(1.0, float(theta_confidence))) * max(0.0, min(1.0, float(exploit_weight)))
    blended = (1.0 - w_br) * float(equilibrium_bid) + w_br * float(best_response_bid)
    return max(lo, min(hi, blended))


class DegradeAction:
    """M6 降级动作（字符串常量）。"""

    KEEP = "keep"
    CONSERVATIVE = "conservative"
    DEFENSIVE = "defensive"
    NO_BID = "no_bid"
    SWITCH_VENUE = "switch_venue"
    ABANDON = "abandon"


@dataclass(frozen=True)
class DegradeVerdict:
    action: str
    risk_scale: float
    reasons: tuple[str, ...]

    @property
    def blocks_bid(self) -> bool:
        return self.action in (DegradeAction.NO_BID, DegradeAction.ABANDON, DegradeAction.SWITCH_VENUE)

    def as_payload(self) -> dict[str, object]:
        return {
            "action": self.action,
            "risk_scale": round(self.risk_scale, 3),
            "blocks_bid": self.blocks_bid,
            "reasons": list(self.reasons),
        }


def degrade(
    *,
    perception_confidence: float = 1.0,
    belief_entropy_norm: float = 0.0,
    opponent_aggression: float = 0.0,
    value_certainty: float = 1.0,
    consecutive_losses: int = 0,
    balance: float | None = None,
    entry_fee: float | None = None,
    clue_conflict: bool = False,
    ocr_abnormal: bool = False,
    confidence_floor: float = 0.8,
    entropy_limit: float = 0.75,
    aggression_limit: float = 0.8,
) -> DegradeVerdict:
    """M6 降级规则表，逐条对应设计文档 §M6「降级规则」。

    判定是**集合式**的：命中的理由全部返回；``action`` 取最严重的一条，
    这样日志能解释"为什么停手"，而不是只给一个结论。
    """
    reasons: list[str] = []
    action = DegradeAction.KEEP
    risk_scale = 1.0

    def escalate(candidate: str) -> None:
        nonlocal action
        order = [
            DegradeAction.KEEP,
            DegradeAction.CONSERVATIVE,
            DegradeAction.DEFENSIVE,
            DegradeAction.SWITCH_VENUE,
            DegradeAction.NO_BID,
            DegradeAction.ABANDON,
        ]
        if order.index(candidate) > order.index(action):
            action = candidate

    if ocr_abnormal or clue_conflict:
        reasons.append("ocr_abnormal" if ocr_abnormal else "clue_conflict")
        escalate(DegradeAction.ABANDON)

    if perception_confidence < confidence_floor:
        reasons.append(f"perception_low({perception_confidence:.2f})")
        escalate(DegradeAction.NO_BID)

    if balance is not None and entry_fee and balance < float(entry_fee) * 3:
        reasons.append(f"balance_tight({balance:.0f}<3×{entry_fee:.0f})")
        escalate(DegradeAction.SWITCH_VENUE)

    if belief_entropy_norm > entropy_limit:
        reasons.append(f"belief_entropy({belief_entropy_norm:.2f})")
        escalate(DegradeAction.CONSERVATIVE)

    if opponent_aggression > aggression_limit and value_certainty < 0.5:
        reasons.append(f"aggressive_opponent({opponent_aggression:.2f})")
        escalate(DegradeAction.DEFENSIVE)

    if consecutive_losses >= 3:
        reasons.append(f"losses_{consecutive_losses}")
        risk_scale = 0.5
        escalate(DegradeAction.CONSERVATIVE)

    return DegradeVerdict(action=action, risk_scale=risk_scale, reasons=tuple(reasons))


def should_fire(
    seconds_left: float | None,
    latency_buffer: float = 0.35,
    epsilon: float = 0.15,
) -> bool:
    """§5.5 出价时机：``t_bid = T_end − latency_buffer − ε``。

    倒计时读不到（``None``）时返回 ``True``：宁可早出手，也不要在已经该出价时
    因为"没有倒计时"而永远不出手。
    """
    if seconds_left is None:
        return True
    return float(seconds_left) <= float(latency_buffer) + float(epsilon)


#: 角色名后面可能跟这些分隔/尾巴（等级、括号、空格）。用白名单而不是"包含"，
#: 否则「优雅」「挽昼夜」这类普通词会把角色"读"出来——那就是编数据。
_CHAR_SUFFIX = " \t　·・（(【[：:|/、,，.。"


def parse_characters(rows) -> tuple[str, ...]:
    """从 OCR 行里认出**确指**的角色名。

    判据：整行去空白后等于角色名，或以角色名开头且紧跟白名单里的分隔符
    （``"雅 Lv.3"``、``"小光（对手）"`` 都算；``"优雅"`` 不算）。
    大厅里到底会不会出现角色名，真局未确认，所以调用方只应把它落日志。
    """
    found: list[str] = []
    for row in rows or ():
        text = str(getattr(row, "text", "") or "").strip()
        if not text:
            continue
        for name in CHARACTERS:
            if not text.startswith(name):
                continue
            rest = text[len(name):]
            if rest == "" or rest[0] in _CHAR_SUFFIX:
                if name not in found:
                    found.append(name)
                break
    return tuple(found)
