"""决策层：期望收益出价 + 对手模型 + 帕累托前沿 + 线索 VOI。

这里只放**能落到一次出价上**的数学，不放装饰性的名词：

* ``expected_profit``：``E[profit](b) = P_win(b) · (E[V] − b)``。
  推导前提写在函数注释里（赢的条件与箱值独立），这是本文件唯一的收益口径。
* ``OpponentBook``：对手最高出价的经验分布，用 Beta 式收缩向先验靠拢。
  没有观测时退化成"出价越高越可能赢"的 logistic 先验，保证最优点在区间内部。
* ``pareto_front``：把 (期望收益, 亏损概率) 的非支配点挑出来，让风险取舍显式化，
  而不是在配置里写死一个比值。
* ``voi_by_outcomes``：``VOI = Σ p·DV(后验) − DV(先前) − 成本``，
  ``DV`` = 在给定分布下能拿到的最好期望收益。线索值不值钱由它算，不靠感觉。

全部纯 stdlib、确定性（随机只用在情景抽样，且可传 seed）。
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Iterable, Sequence

BID_STEP_DEFAULT = 500_000


# --------------------------------------------------------------------------
# 口径
# --------------------------------------------------------------------------
def expected_profit(bid: int, mean_value: float, p_win: float) -> float:
    """单次出价的期望收益（本文件唯一口径）。

    赢的条件是"没有别人出得更高"，它由对手的出价决定；箱值 V 由盘面决定。
    二者独立时 ``E[V − b | 赢] = E[V] − b``，于是

        E[profit](b) = P_win(b) · (E[V] − b)

    不独立的情形（对手比你更会估价）这里不做假设，也不假装能估。
    """
    return p_win * (mean_value - bid)


def loss_probability(bid: int, cdf) -> float:
    """付得比箱值高的概率 ``P(V ≤ b)``；cdf 是 ``Distribution.cdf``。

    注意方向：``1 - cdf(b)`` 是 ``P(V > b)``，那是"赢面"不是"亏面"。
    早先的实现把两者搞反（显示出来的是赢面却叫 loss_prob），已按名字修正。
    """
    return max(0.0, min(1.0, cdf(bid)))


# --------------------------------------------------------------------------
# 对手模型
# --------------------------------------------------------------------------
@dataclass
class OpponentBook:
    """对手最高出价 / 估值的经验分布（按剩余轮次分桶）。

    归一化的理由：不同局的箱值量级差一倍以上，直接记裸出价会把两局混在一起。
    收缩的理由：一局之内能观测到的对局通常只有个位数，纯经验 CDF 会在尾部乱跳。
    """

    prior_mid: float = 0.62
    prior_slope: float = 8.0
    prior_weight: float = 4.0
    buckets: dict[int, list[float]] = field(default_factory=dict)

    def observe(self, rival_top: int, ref_value: float, remaining: int = 0) -> None:
        if rival_top <= 0 or ref_value <= 0:
            return
        x = min(1.5, max(0.0, rival_top / float(ref_value)))
        self.buckets.setdefault(int(remaining), []).append(x)

    def _samples(self, remaining: int | None) -> list[float]:
        if remaining is None:
            return [v for xs in self.buckets.values() for v in xs]
        exact = self.buckets.get(int(remaining), [])
        if exact:
            return list(exact)
        near = []
        for k in (remaining - 1, remaining + 1, remaining - 2, remaining + 2):
            near.extend(self.buckets.get(k, []))
        return near

    def p_prior(self, bid: int, ref_value: float) -> float:
        if ref_value <= 0:
            return 0.0
        x = bid / float(ref_value)
        return 1.0 / (1.0 + math.exp(-self.prior_slope * (x - self.prior_mid)))

    def p_win(self, bid: int, ref_value: float, remaining: int | None = None) -> float:
        """``P(没有对手出得比我高)``，经验与先验按样本量加权。"""
        prior = self.p_prior(bid, ref_value)
        xs = self._samples(remaining)
        if not xs or ref_value <= 0:
            return prior
        x = bid / float(ref_value)
        below = sum(1 for v in xs if v < x)
        n = len(xs)
        empirical = (below + 1.0) / (n + 2.0)  # Laplace
        w = n / (n + self.prior_weight)
        return (1.0 - w) * prior + w * empirical

    def sample_ceilings(self, n: int, ref_value: float, remaining: int | None = None,
                        rng: random.Random | None = None) -> list[float]:
        """抽 n 个对手最高出价（绝对金额），供情景法交叉验证。"""
        rng = rng or random.Random(0)
        xs = self._samples(remaining)
        out: list[float] = []
        for _ in range(max(0, n)):
            if xs and rng.random() < len(xs) / (len(xs) + self.prior_weight):
                out.append(rng.choice(xs) * ref_value)
            else:
                # 先验：logistic 的逆 CDF
                u = min(0.999, max(0.001, rng.random()))
                x = self.prior_mid + math.log(u / (1.0 - u)) / self.prior_slope
                out.append(max(0.0, x) * ref_value)
        return out


# --------------------------------------------------------------------------
# 出价优化
# --------------------------------------------------------------------------
@dataclass
class BidAdvice:
    bid: int | None
    expected_profit: float
    p_win: float
    p_loss: float
    mean_value: float
    cap: int | None
    reason: str = ""

    def summary(self) -> dict:
        return {
            "bid": self.bid,
            "expected_profit": int(round(self.expected_profit)),
            "p_win": round(self.p_win, 4),
            "p_loss": round(self.p_loss, 4),
            "mean_value": int(round(self.mean_value)),
            "cap": self.cap,
            "reason": self.reason,
        }


def _grid(step: int, start_bid: int, cap: int) -> list[int]:
    step = max(1, int(step))
    first = max(step, int(start_bid))
    out = list(range(first, cap + 1, step))
    if cap not in out and cap >= first:
        out.append(cap)
    return out


def optimal_bid(dist, book: OpponentBook, *, cap: int, remaining: int | None = None,
                step: int = BID_STEP_DEFAULT, start_bid: int = 600_000,
                min_profit: float = 0.0) -> BidAdvice:
    """在 ``[start_bid, cap]`` 的合法价阶梯上最大化 ``P_win·(E[V]−b)``。

    ``cap`` 由上层给（预算 / 止损 / 目标价），本函数**不会**突破它；
    ``min_profit`` 是"懒得赢"的门槛，期望收益不到就建议不出价。
    """
    mean_value = float(dist.mean)
    if cap is None or cap <= 0 or mean_value <= 0:
        return BidAdvice(None, 0.0, 0.0, 0.0, mean_value, cap, "无可用上限或估值")

    best: BidAdvice | None = None
    for b in _grid(step, start_bid, int(cap)):
        pw = book.p_win(b, mean_value, remaining)
        ep = expected_profit(b, mean_value, pw)
        if best is None or ep > best.expected_profit:
            best = BidAdvice(b, ep, pw, loss_probability(b, dist.cdf), mean_value, int(cap))
    if best is None:
        return BidAdvice(None, 0.0, 0.0, 0.0, mean_value, cap, "价阶梯为空")
    if best.expected_profit <= min_profit:
        best.bid = None
        best.reason = f"期望收益 {best.expected_profit:,.0f} 未过门槛"
    return best


def pareto_front(advices: Iterable[BidAdvice]) -> list[BidAdvice]:
    """(期望收益↑, 亏损概率↓) 的非支配点，按出价升序返回。

    三个点以内就直接用；多于三个时上层按风险档位挑，不要在这里替用户做价值判断。
    """
    rows = [a for a in advices if a.bid]
    front: list[BidAdvice] = []
    for a in rows:
        dominated = any(
            (b.expected_profit >= a.expected_profit and b.p_loss <= a.p_loss)
            and (b.expected_profit > a.expected_profit or b.p_loss < a.p_loss)
            for b in rows
        )
        if not dominated:
            front.append(a)
    return sorted(front, key=lambda a: (a.bid or 0))


# --------------------------------------------------------------------------
# 线索的期望价值
# --------------------------------------------------------------------------
def decision_value(dist, book: OpponentBook, *, cap: int, remaining: int | None = None,
                   step: int = BID_STEP_DEFAULT, start_bid: int = 600_000) -> float:
    """给定分布能拿到的最好期望收益（VOI 的基准量）。"""
    advice = optimal_bid(dist, book, cap=cap, remaining=remaining, step=step,
                         start_bid=start_bid)
    return max(0.0, advice.expected_profit)


def voi_by_outcomes(dist_before, outcomes: Sequence[tuple[float, object]], *, cost: float,
                    book: OpponentBook, cap: int, remaining: int | None = None,
                    step: int = BID_STEP_DEFAULT, start_bid: int = 600_000) -> dict:
    """``VOI = Σ p·DV(买到线索后的分布) − DV(买之前) − 成本``。

    ``outcomes`` 是 (概率, 分布) 的可枚举结果；调用方负责给出"这条线索可能读到什么"。
    给不出结果分布时**不要**调用本函数——那说明这条线索建模不清，硬算等于编数字。
    """
    base = decision_value(dist_before, book, cap=cap, remaining=remaining,
                          step=step, start_bid=start_bid)
    total_p = sum(p for p, _ in outcomes) or 1.0
    after = sum((p / total_p) * decision_value(d, book, cap=cap, remaining=remaining,
                                               step=step, start_bid=start_bid)
                for p, d in outcomes)
    gain = after - base
    return {
        "voi": gain - cost,
        "expected_gain": gain,
        "cost": cost,
        "dv_before": base,
        "dv_after": after,
        "worth_it": gain - cost > 0,
    }
