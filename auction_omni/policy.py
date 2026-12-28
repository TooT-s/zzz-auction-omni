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
    "CHARACTER_ALIASES",
    "CHARACTER_MECHANICS",
    "AGGRESSION",
    "DEFAULT_PROFILES",
    "BASE_SCORE",
    "ENTRY_FEE",
    "LobbyContext",
    "CharacterChoice",
    "DegradeVerdict",
    "DegradeAction",
    "choose_character",
    "parse_characters",
    "aggression_prior",
    "mechanics_of",
    "ruin_probability",
    "blend_bids",
    "degrade",
    "should_fire",
]

#: 12 位竞拍人的**短名**，也是本模块对外的键。顺序即"没有 matchup 时"的展示顺序。
CHARACTERS: tuple[str, ...] = (
    "小光", "雅", "妮可", "南宫", "挽昼", "赛维里安",
    "菲欧妮", "卡芙卡", "蕾米", "艾莲", "薇薇安", "佩洛伊斯",
)

#: 短名 → 屏幕上可能出现的其它写法（含全名）。OCR 文本按**最长别名优先**匹配，
#: 否则 ``蕾米埃尔·丹`` 会被 2 字别名 ``蕾米`` 抢走，``叶瞬光`` 也匹配不上 ``小光``。
#: 这些别名来自社区资料（NGA「拍卖大亨」角色简评等），**未在游戏内逐条核对**。
CHARACTER_ALIASES: dict[str, tuple[str, ...]] = {
    "小光": ("小光", "叶瞬光"),
    "雅": ("雅", "星见·雅", "星见雅"),
    "妮可": ("妮可", "妮可·德马拉"),
    "南宫": ("南宫", "南宫羽"),
    "挽昼": ("挽昼",),
    "赛维里安": ("赛维里安",),
    "菲欧妮": ("菲欧妮",),
    "卡芙卡": ("卡芙卡",),
    "蕾米": ("蕾米", "蕾米埃尔·丹", "蕾米埃尔"),
    "艾莲": ("艾莲", "艾莲·乔", "艾莲乔"),
    "薇薇安": ("薇薇安", "薇薇安·班希"),
    "佩洛伊斯": ("佩洛伊斯", "佩佩"),
}

#: 一句话机制，只进日志与设置页，不参与计算（没有实测标定，不拿它当收益模型）。
CHARACTER_MECHANICS: dict[str, str] = {
    "小光": "R1~R3 品类逐轮排空（社区公认最强，3T 可开图）",
    "雅": "R1~R3 排空 C/B/A（中级场稳健）",
    "妮可": "R4 已知品质全轮廓（前期信息强）",
    "南宫": "R1 灰框限 {3,5}（收藏/珠宝向）",
    "挽昼": "高阶线索（4★+）过滤",
    "赛维里安": "拍得线索 +2 完整",
    "菲欧妮": "R2~R4 高抢拍威胁",
    "卡芙卡": "R1 锁定 Z 级总数（下限低）",
    "蕾米": "R4 品质全显",
    "艾莲": "R2 排空收藏纪念",
    "薇薇安": "R2/R3 线索窃取",
    "佩洛伊斯": "累计 3 次免费线索",
}

#: §M0 的策略画像：防守（雅）/ 价值（小光、挽昼、妮可）/ 激进（卡芙卡、南宫、菲欧妮）/ 均衡。
DEFAULT_PROFILES: dict[str, str] = {
    "雅": "defensive",
    "小光": "value",
    "卡芙卡": "aggressive",
    "南宫": "aggressive",
    "挽昼": "value",
    "蕾米": "balanced",
    "妮可": "value",
    "艾莲": "balanced",
    "薇薇安": "balanced",
    "赛维里安": "balanced",
    "佩洛伊斯": "balanced",
    "菲欧妮": "aggressive",
}

#: **未标定**先验：社区资料给出的强弱序（叶瞬光/星见雅/妮可偏强，卡芙卡下限低，
#: 蕾米/菲欧妮/佩洛伊斯/艾莲偏弱），再按设计文档"雅在低资金场、小光在高资金场"微调。
#: 它的**唯一**用途是给选角色排序；有了实盘统计就用 ``base_scores=`` 覆盖。
BASE_SCORE: dict[str, float] = {
    "小光": 1.08,
    "雅": 1.02,
    "妮可": 1.00,
    "南宫": 0.98,
    "挽昼": 0.97,
    "赛维里安": 0.96,
    "菲欧妮": 0.95,
    "卡芙卡": 0.94,
    "蕾米": 0.93,
    "艾莲": 0.92,
    "薇薇安": 0.91,
    "佩洛伊斯": 0.90,
}

#: 每个角色"平均愿意往上抬价"的倾向先验，供 :func:`aggression_prior` 用：
#: 只影响对手模型的先验，不改变同场内已观测到的出价。
AGGRESSION: dict[str, float] = {
    "卡芙卡": 0.72,
    "菲欧妮": 0.70,
    "南宫": 0.68,
    "小光": 0.60,
    "薇薇安": 0.55,
    "妮可": 0.55,
    "赛维里安": 0.55,
    "挽昼": 0.50,
    "蕾米": 0.50,
    "艾莲": 0.50,
    "雅": 0.45,
    "佩洛伊斯": 0.45,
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


#: ``[(别名, 短名), ...]``，按别名长度降序。长名先试，``蕾米埃尔·丹`` 才不会被
#: ``蕾米`` 抢走、``叶瞬光`` 才能落到 ``小光`` 上。
_ALIAS_INDEX: tuple[tuple[str, str], ...] = tuple(
    sorted(
        ((alias, name) for name, aliases in CHARACTER_ALIASES.items() for alias in aliases),
        key=lambda pair: (-len(pair[0]), pair[1]),
    )
)


def parse_characters(rows) -> tuple[str, ...]:
    """从 OCR 行里认出**确指**的角色名。

    判据：整行去空白后等于角色名，或以角色名开头且紧跟白名单里的分隔符
    （``"雅 Lv.3"``、``"小光（对手）"`` 都算；``"优雅"`` 不算）。
    别名（全名、惯用简称）按长度降序匹配，命中即归一到 :data:`CHARACTERS` 的短名。
    大厅里到底会不会出现角色名，真局未确认，所以调用方只应把它落日志。
    """
    found: list[str] = []
    for row in rows or ():
        text = str(getattr(row, "text", "") or "").strip()
        if not text:
            continue
        for alias, name in _ALIAS_INDEX:
            if not text.startswith(alias):
                continue
            rest = text[len(alias):]
            if rest == "" or rest[0] in _CHAR_SUFFIX:
                if name not in found:
                    found.append(name)
                break
    return tuple(found)


def aggression_prior(characters) -> float:
    """同桌里有谁 → 期望的"抬价倾向"先验（0~1，无人认识时给 0.55）。

    这是对手模型的**先验**：同场已观测到的最高出价永远优先于它。
    传进来的名字不在 :data:`AGGRESSION` 里就直接忽略，不猜。
    """
    known = [AGGRESSION[name] for name in characters or () if name in AGGRESSION]
    if not known:
        return 0.55
    return sum(known) / len(known)


def mechanics_of(characters) -> dict[str, str]:
    """角色 → 机制一句话（只给日志和设置页看，不参与任何计算）。"""
    return {name: CHARACTER_MECHANICS[name] for name in characters or () if name in CHARACTER_MECHANICS}
