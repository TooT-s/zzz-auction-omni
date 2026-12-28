"""硬护栏：任何"这一手要不要出"都必须先过这里，再谈收益。

来源与取舍：CA-EBEP 文档 M7 给了四条规则（R1 上限、R2 单局最大亏损、
R3 感知置信度、外加"出价不超过估值分位数减沉没成本"）。本项目按**真实可得字段**
落地，并补一条"超价惩罚"——因为游戏规则里落拍者能分走溢价，超价对赢家是纯亏：

R1 上限      ``bid <= cap``（策略层给的 P75 / 风险档上限）
R2 最大亏损   ``bid - P25 > max_loss_ratio * bank`` → 拒绝（bank 未知则跳过）
R3 感知置信度 ``confidence < min_confidence`` → 拒绝
R4 超价惩罚   ``p_win*(mean-bid) - premium_weight*max(0, bid-P50) <= 0`` → 拒绝

**为什么是"惩罚"而不是"约束"**：只剩收益项不好把"贵得离谱"和"赢面很小"分开。
把超出 P50 的部分单独计一次成本（默认权重 1.25，即超 1 万按 1.25 万算），
才能同时挡住"高价低胜率"和"贴着上限硬顶"两类亏损。

全程只做纯函数计算，不碰 UI、不写日志、不读配置——调用方负责传值与记录。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Sequence


@dataclass(frozen=True)
class Verdict:
    """护栏结论。``allowed=False`` 时 ``reasons`` 至少一项。"""

    allowed: bool
    reasons: tuple[str, ...] = ()
    detail: Mapping[str, float] = field(default_factory=dict)

    def summary(self) -> dict:
        return {
            "allowed": self.allowed,
            "reasons": list(self.reasons),
            **{k: round(v) for k, v in self.detail.items()},
        }


def parse_confidence(observation: Mapping[str, object], clues_found: int = 0) -> float:
    """盘面解析置信度（启发式，0–1）。

    没有标定过真值分布，所以只用来挡"明显没看清"的情况：
    缺轮次、缺盘面格数、线索行数为 0 却声称有线索，各扣一档。
    """
    score = 1.0
    if not observation.get("round"):
        score -= 0.30
    if not observation.get("cells") and not observation.get("reveals"):
        score -= 0.20
    raw = observation.get("clues") or ()
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        if len(raw) == 0 and clues_found:
            score -= 0.25
        for row in raw:
            if isinstance(row, Mapping) and row.get("unknown"):
                score -= 0.15
    return max(0.0, min(1.0, score))


def _positive(value: object) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    return number if number > 0 else 0.0


def resolve_bank(
    payload: Mapping | None, last_balance: float | None = None
) -> tuple[float, str]:
    """R2 用的「银行」到底取哪个数：``payload.bank`` → ``payload.balance`` → 上次余额 → 0。

    返回 ``(金额, 来源)``。来源要写进日志：不带来源时，读日志的人无法区分
    「R2 真的按 1,500,000 拦过」和「R2 拿到 0，其实一次都没生效」。
    """
    data: Mapping = payload if isinstance(payload, Mapping) else {}
    for key in ("bank", "balance"):
        value = _positive(data.get(key))
        if value:
            return value, key
    fallback = _positive(last_balance)
    if fallback:
        return fallback, "last_balance"
    return 0.0, "none"


def check(
    *,
    bid: int,
    dist: object,
    cap: int | None = None,
    p_win: float = 1.0,
    bank: float = 0.0,
    max_loss_ratio: float = 0.0,
    confidence: float = 1.0,
    min_confidence: float = 0.0,
    premium_weight: float = 0.0,
    min_net_profit: float = 0.0,
    value_floor_margin: float = 0.0,
) -> Verdict:
    """四道闸。任一不过就 ``allowed=False``，理由按发生顺序累积。

    ``dist`` 需要有 ``mean`` 与 ``quantiles["P25"/"P50"]``（本包的 ``Distribution``）。
    """
    reasons: list[str] = []
    quantiles = getattr(dist, "quantiles", {}) or {}
    mean = float(getattr(dist, "mean", 0.0) or 0.0)
    p25 = float(quantiles.get("P25", mean))
    p50 = float(quantiles.get("P50", mean))
    floor = known_floor(dist)
    amount = int(bid)

    if cap is not None and amount > int(cap):
        reasons.append(f"R1_cap_{int(cap)}")

    if bank > 0 and max_loss_ratio > 0 and (amount - p25) > max_loss_ratio * float(bank):
        reasons.append(f"R2_max_loss_{(amount - p25):.0f}")

    if min_confidence > 0 and confidence < min_confidence:
        reasons.append(f"R3_confidence_{confidence:.2f}")

    premium = max(0.0, float(amount) - p50) * float(premium_weight)
    net = float(p_win) * (mean - float(amount)) - premium
    if premium_weight > 0 and net <= float(min_net_profit):
        reasons.append(f"R4_net_{net:.0f}")

    if value_floor_margin > 0 and floor > 0 and floor < amount * (1.0 + float(value_floor_margin)):
        reasons.append(f"R5_floor_{floor:.0f}")

    return Verdict(
        allowed=not reasons,
        reasons=tuple(reasons),
        detail={
            "bid": float(amount),
            "mean": mean,
            "p25": p25,
            "p50": p50,
            "p_win": float(p_win),
            "premium": premium,
            "net": net,
            "floor": floor,
        },
    )


def known_floor(dist: object) -> float:
    """能证明的**最低**箱值：收紧区间下端的最大值，没有就退回 P10。

    取最大而不是最小，是因为多条线索各给一个下界时，只有最严的那条能当证据；
    取最小会把"某条线索说可能很低"误当成"果然很低"。

    ``Distribution`` 里 ``tightened`` 是**布尔**（是否收紧成功），真正的区间在
    ``intervals``：元素形如 ``('q', 'S', lo, hi)`` 或 ``(lo, hi)``。
    """
    quantiles = getattr(dist, "quantiles", {}) or {}
    base = float(quantiles.get("P10", getattr(dist, "mean", 0.0)) or 0.0)
    intervals = getattr(dist, "intervals", ()) or ()
    lows: list[float] = []
    for item in intervals:
        if not isinstance(item, (tuple, list)):
            continue
        try:
            lo = float(item[2] if len(item) >= 4 else item[0])
        except (TypeError, IndexError, ValueError):
            continue
        if lo > 0:
            lows.append(lo)
    if lows:
        return max(lows)
    # 收紧失败时 intervals 为空，但 ``tightened`` 为真说明模型自己知道口径不可信：
    # 这时退回 P10 会把"我不确定"当成"我知道"，所以宁可用更保守的 P10*0.8。
    return base * 0.8 if getattr(dist, "tightened", False) else base
