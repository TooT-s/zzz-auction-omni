"""报价策略：把"估值上下界 + 余额 + 剩余轮次"翻成具体出价动作。

三种风格不是一个数值旋钮，而是三种不同的风险姿态：

* ``insurance``（最低一口）：每轮只加一个最小档，把"别人接不接"交给运气。
  单位时间收益最高，但拿到的东西最差。
* ``cover``（一口到顶）：直接顶到自己的走开价，缩短对局时长。
  单局收益最好，但一轮就把预算暴露完了。
* ``gradual``（阶梯）：按剩余轮次把差值摊开，最后一轮再决定是否追。
  折中，也是唯一能"根据前几轮观察到的对手强度"调整的风格。

所有策略共用同一条下线：``走开价 = min(上界 - 风险准备金, 可用预算)``。
上界都撑不到成本时不报价——这是唯一必须硬执行的规则。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

RESERVE_RATIO = {"conservative": 0.15, "balanced": 0.08, "aggressive": 0.03}
STYLES = ("insurance", "cover", "gradual")


@dataclass(frozen=True)
class BidPlan:
    action: str                  # "bid" | "hold" | "abandon"
    target: int = 0
    walk_away: int = 0
    style: str = "gradual"
    reason: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)

    @property
    def is_bid(self) -> bool:
        return self.action == "bid"

    def as_payload(self) -> dict[str, Any]:
        return {"action": self.action, "target": self.target, "walk_away": self.walk_away,
                "style": self.style, "reason": self.reason, **self.evidence}


def walk_away_price(
    *,
    hi: int,
    cost_so_far: int,
    budget: int,
    risk: str = "balanced",
    reserve_ratio: Optional[float] = None,
) -> int:
    """最高可出的价：上界扣掉风险准备金，再与"预算 - 已花"取小。"""
    ratio = RESERVE_RATIO.get(risk, RESERVE_RATIO["balanced"]) if reserve_ratio is None else reserve_ratio
    reserve = int(hi * max(0.0, ratio))
    return max(0, min(hi - reserve, budget - cost_so_far))


def plan_final_bid(
    *,
    hi: int,
    lo: int,
    current_highest: int,
    step: int,
    remaining_rounds: int,
    cost_so_far: int,
    budget: int,
    style: str = "gradual",
    risk: str = "balanced",
    min_profit: int = 0,
) -> BidPlan:
    """终拍报价。``step`` 是该场次的最小加价档。"""
    if hi <= 0:
        return BidPlan("abandon", reason="没有估值上界，不参与", style=style)
    ceiling = walk_away_price(hi=hi, cost_so_far=cost_so_far, budget=budget, risk=risk)
    if ceiling <= current_highest:
        return BidPlan("hold", walk_away=ceiling, style=style,
                       reason=f"走开价 {ceiling:,} 已不高于榜首 {current_highest:,}")
    if hi - min_profit < cost_so_far + current_highest + step:
        return BidPlan("abandon", walk_away=ceiling, style=style,
                       reason=f"即使按上界 {hi:,} 成交也够不到目标利润 {min_profit:,}")

    step = max(1, int(step))
    floor_bid = current_highest + step
    if floor_bid > ceiling:
        return BidPlan("hold", walk_away=ceiling, style=style,
                       reason=f"最低可出的 {floor_bid:,} 已超过走开价 {ceiling:,}")

    if style == "cover":
        target = ceiling if remaining_rounds <= 1 else min(ceiling, max(floor_bid, (lo + hi) // 2))
        why = "一口到顶（剩余轮次不足时直接走开价）"
    elif style == "insurance":
        target = floor_bid
        why = "只出最低一口"
    else:  # gradual
        rounds = max(1, remaining_rounds)
        span = max(0, ceiling - current_highest)
        target = current_highest + max(step, span // rounds)
        target = min(target, ceiling)
        why = f"按剩余 {rounds} 轮摊开加价"

    target = max(floor_bid, min(target, ceiling))
    return BidPlan("bid", target=target, walk_away=ceiling, style=style, reason=why,
                   evidence={"lo": lo, "hi": hi, "remaining_rounds": remaining_rounds})


def plan_clue_bid(
    *,
    expected_gain: int,
    current_price: int,
    step: int,
    budget_left: int,
    max_clue_bid: int = 0,
) -> BidPlan:
    """线索竞拍：只在"这条线索的边际收益 > 出价"时才加，且受硬上限约束。"""
    step = max(1, int(step))
    cap = expected_gain - max(0, expected_gain) // 5   # 留 20% 安全边际
    if max_clue_bid > 0:
        cap = min(cap, max_clue_bid)
    cap = min(cap, budget_left)
    if cap <= current_price or cap < current_price + step:
        return BidPlan("hold", walk_away=max(0, cap), reason=f"线索边际收益 {expected_gain:,} 撑不到 {current_price + step:,}")
    return BidPlan("bid", target=min(current_price + step, cap), walk_away=cap,
                   reason=f"线索边际收益 {expected_gain:,}，上限 {cap:,}",
                   evidence={"expected_gain": expected_gain})


def unit_time_score(net: int, seconds: float) -> float:
    """单位时间收益（硬币/分钟）。挂机的真实指标，不是单局收益。"""
    if seconds <= 0:
        return 0.0
    return net / (seconds / 60.0)
