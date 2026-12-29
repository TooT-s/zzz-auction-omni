"""低价出价：把「置信度不足 → 永不出价」改造成「按估值下沿打折出价」。

依据（2026-12-29 检索，见 docs/12-结算公式与出价期望.md）：
- 得标者净收益 = 实际价值 − 支出（出价 + 线索费 + 入场费）。
- 未得标者拿到的是 ``max(得标者支出 − 实际价值, 0) / 4``，再扣自己的成本。
  也就是说：**只在赢家出价高于价值时**，没拍上的人才分到钱；赢家低价拿货时，
  其他人只亏自己的成本。
- 推论：长期不出价的 EV 是负的（每局固定亏入场费 + 线索费），所以"看牌不叫价"
  不是保守策略，是把入场费白送出去。正确做法是 —— 只在
  ``出价 < 期望价值 − 自己的成本`` 时出价，且永不超过这个上界。

``plan_bid`` 就是这条不等式的实现：用估值下沿 ``low`` 打个折扣当作期望价值，
再扣掉本局已花的成本，得到"还能出到多少"。下沿而不是中值——估值是 `[low, high]`
区间，用中值会在区间宽的时候高估。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

# 各场次的最低加价档（真机拍卖场，单位：硬币）。
# 大众场 +20K、新贵场 +250K、富豪场 +500K；与 const.ARENA_BID_STEPS 同源。
# 键名必须是 const 的规范名 public/upstart/tycoon —— 早前写成
# public/nouveau/luxury，而调用方传的是规范名，于是新贵/富豪一律落回 20,000
# （少 12.5×/25×，等于每次加价都被系统当成"加价不足"）。
ARENA_STEP: dict[str, int] = {"public": 20_000, "upstart": 250_000, "tycoon": 500_000}
# 旧键名保留一档别名，避免外部脚本传法语名时静默拿到 20,000
ARENA_STEP_ALIASES: dict[str, str] = {
    "nouveau": "upstart", "newmoney": "upstart",
    "luxury": "tycoon", "rich": "tycoon",
}

# 折扣：估值下沿还要再打掉这么多，用来吸收"下沿也偏高"与对手抬价。
# 0.85 是保守起点，靠回测（backtest.py）与真机净收益调。
DEFAULT_RATIO = 0.85


@dataclass(frozen=True)
class DegradedBid:
    """一次"降级出价"的结论。``target <= 0`` 表示这局真的不该出价。"""

    target: int
    low: int
    ratio: float
    costs: int
    step: int
    reason: str

    @property
    def ok(self) -> bool:
        return self.target > 0

    def as_payload(self) -> dict[str, Any]:
        return {
            "target": self.target,
            "low": self.low,
            "ratio": round(self.ratio, 3),
            "costs": self.costs,
            "step": self.step,
            "reason": self.reason,
        }


def blend_reference_low(ref_low: int, ref_high: int, blend: float, floor: int = 0) -> int:
    """把「游戏给的整箱区间」变成出价基准：下沿 + blend×(上沿−下沿)。

    真机 20:23 一局：区间 142,700–858,900、实际箱值 284,100、对手成交 231,800。
    旧口径只拿下沿再打 85 折（121,295），比游戏给的下沿还低 → 所有"下沿之上但
    仍在区间内"的赢局都被主动放弃。往中值走一点就能覆盖到 24 万这一档。
    """
    lo = max(0, int(ref_low or 0))
    hi = max(0, int(ref_high or 0))
    if blend <= 0 or hi <= lo:
        return max(int(floor or 0), lo)
    return max(int(floor or 0), int(lo + blend * (hi - lo)))


def plan_bid(
    *,
    low: Optional[int],
    costs: int,
    arena: str,
    highest: int = 0,
    balance: Optional[int] = None,
    hard_cap: Optional[int] = None,
    ratio: float = DEFAULT_RATIO,
) -> DegradedBid:
    """按"估值下沿 × 折扣 − 已花成本"给出可出的最高价。

    - ``low`` 为空（估值根本没算出来）→ 不出价，理由写清楚，不做无根据的猜。
    - 出价必须 ≥ 当前最高价 + 该场次最低加价，否则这一口根本发不出去。
    - ``balance`` / ``hard_cap`` 任一不足都直接截断；硬上限优先。
    """
    ratio = max(0.1, min(1.0, float(ratio)))
    arena_key = str(arena or "").strip().lower()
    arena_key = ARENA_STEP_ALIASES.get(arena_key, arena_key)
    step = ARENA_STEP.get(arena_key, 20_000)
    if low is None or int(low) <= 0:
        return DegradedBid(0, 0, ratio, int(costs), step, "no_valuation")
    ceiling = int(int(low) * ratio) - int(costs)
    if hard_cap:
        ceiling = min(ceiling, int(hard_cap))
    if balance:
        ceiling = min(ceiling, int(balance))
    # 出价必须比当前最高价至少高一档
    target = max(0, ceiling)
    floor = int(highest) + step if highest else 0
    if target and floor and target < floor:
        return DegradedBid(0, int(low), ratio, int(costs), step,
                           f"below_min_step(floor={floor})")
    if target <= 0:
        return DegradedBid(0, int(low), ratio, int(costs), step, "no_room")
    return DegradedBid(target, int(low), ratio, int(costs), step, "ok")


def should_buy_clue(*, price: Optional[int], max_price: int, bought: int, limit: int = 1) -> bool:
    """线索值不值得买。

    真局规则：个人线索每回合 3 选 1，买了立刻扣费，且**已买/已公示的线索不会
    再进本局候选池** —— 所以买线索是单向的信息投资，价格上限必须硬。
    一条线索的期望价值远高于 6,000（大众场值 20~40 万），所以默认上限 30,000
    在这个量级下等价于"只要买得起就买"。
    """
    if bought >= max(0, int(limit)):
        return False
    if price is None:
        return False
    return 0 < int(price) <= int(max_price)
