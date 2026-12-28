"""整数格点收紧：把「均价」这类显示值还原成可用的整数区间。

背景（为什么这一步比加权重更要）：

* 游戏里显示的价格都被量化过——单件价值落在品质对应的最小计价单位上，
  均值又按显示精度四舍/截断。于是对「n 件、均价 avg」的组，
  真实总额只可能落在
      ``[ceil(n*(avg-tick)), floor(n*(avg+tick))] ∩ quantum·Z``
  这条交集里。当 tick 小、quantum 大时（典型：万元级显示 + 千/万级计价单位），
  候选总额只有个位数——这是一个**精确**约束，不需要任何训练数据。
* 只把它当高斯软权重（``_avg_clue_logweight``）会把概率质量摊到不合法总额上，
  区间端点因此被拉宽。

与上游 ``solver_utils.avg_bounds`` / ``snap_avg_total`` 的差别（同骨架，接口不同）：

1. ``avg_bounds`` 返回 ±1 tick 的对称区间并直接乘 count，本模块把 tick 与
   **量子**（quantum，由 catalog 实测 gcd 得出）分开，先取区间再求格点。
2. ``snap_avg_total`` 只返回**一个**总额（最近的格点），信息被压掉；本模块返回
   ``candidates()`` 全集，调用方可以按先验再排序。
3. 量子不照抄上游常量表，而是 ``derive_quantum()`` 从随包 catalog 实测 gcd 推出
   （见 ``docs/07``：本项目 catalog 的每品质 gcd 与上游常量一致的那一条已被复核，
   不一致的以实测为准）。
"""

from __future__ import annotations

import math
from fractions import Fraction
from typing import Iterable, Sequence

#: 显示值与单价的常见量化层级（宁多勿少，实际用 gcd 过滤）。
LEVELS: tuple[int, ...] = (1, 10, 50, 100, 500, 1_000, 10_000, 50_000, 100_000, 500_000)


def _gcd(a: int, b: int) -> int:
    return math.gcd(abs(int(a)), abs(int(b)))


def gcd_many(values: Iterable[int]) -> int:
    """一串正整数的 gcd；空集返回 0。"""
    g = 0
    for v in values:
        g = _gcd(g, v)
        if g == 1:
            return 1
    return g


def _value_of(item: object) -> int:
    """单件价值。兼容本包 ``Item.p`` 与外部对象 ``value`` / ``price``。"""
    for name in ("p", "value", "price"):
        got = getattr(item, name, None)
        if isinstance(got, (int, float)) and got > 0:
            return int(got)
    return 0


QUALITY_KEYS: dict[str, int] = {"C": 1, "B": 2, "A": 3, "S": 4, "Z": 5}


def quality_key(value: object) -> int:
    """品质键：``C/B/A/S/Z`` 或数字都接受，认不出返回 0。"""
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value or "").strip().upper()
    if text in QUALITY_KEYS:
        return QUALITY_KEYS[text]
    try:
        return int(text)
    except (TypeError, ValueError):
        return 0


def _quality_of(item: object) -> int:
    """品质。本包 ``Item.q`` 是 ``S/A/...`` 字符串，统一转成数字键。"""
    got = getattr(item, "q", None)
    if got is None:
        got = getattr(item, "quality", None)
    return quality_key(got)


def derive_quantum(items: Iterable[object], *, levels: Sequence[int] = LEVELS) -> dict[int, int]:
    """从 catalog 实测每个品质的单价格点，返回 ``{quality: quantum}``（键 0 为全局）。"""
    by_quality: dict[int, list[int]] = {}
    for it in items:
        value = _value_of(it)
        quality = _quality_of(it)
        if value <= 0:
            continue
        by_quality.setdefault(quality, []).append(value)

    def coarsest(values: list[int]) -> int:
        g = gcd_many(values) or 1
        best = 1
        for level in levels:
            if level <= g and g % level == 0:
                best = max(best, level)
        return best

    out: dict[int, int] = {}
    for quality, values in by_quality.items():
        out[quality] = coarsest(values)
    out[0] = coarsest([v for values in by_quality.values() for v in values]) if by_quality else 1
    return out


def infer_tick(magnitude: float, *, is_avg: bool = True) -> int:
    """由显示幅值推显示精度（tick）。

    亿元级按万、百万级按万、十万级按百、万级按十；均值额外允许 1。
    与上游 ``infer_ulp`` 的区别：按数量级分档而不是判 ``% 10000``，因为
    ``325.83K`` 这类带两位小数的均值在 10 万级，上游会误判成 tick=10。
    """
    m = abs(float(magnitude))
    if m <= 0:
        return 0
    if m >= 10_000_000:
        return 10_000
    if m >= 1_000_000:
        return 1_000
    if m >= 100_000:
        return 100
    if m >= 10_000:
        return 10
    return 1 if is_avg else 0


def total_interval(
    avg: float,
    count: int,
    *,
    tick: int | None = None,
    quantum: int = 1,
) -> tuple[int, int] | None:
    """均价 → 总额的整数区间（闭区间，含端点）；无可行总额时返回 ``None``。

    ``tick`` 为显示精度（未给则按幅值推），``quantum`` 为单价格点。
    """
    n = int(count)
    if n <= 0:
        return None
    tick = infer_tick(avg) if tick is None else int(tick)
    lower = Fraction(str(avg)) - tick
    upper = Fraction(str(avg)) + tick
    lo = math.ceil(n * lower)
    hi = math.floor(n * upper)
    q = max(1, int(quantum))
    lo = ((lo + q - 1) // q) * q
    hi = (hi // q) * q
    if lo > hi:
        return None
    return lo, hi


def candidates(
    avg: float,
    count: int,
    *,
    tick: int | None = None,
    quantum: int = 1,
    limit: int = 16,
) -> list[int]:
    """区间内的全部格点总额（按与 ``count*avg`` 的距离升序，最多 ``limit`` 个）。"""
    rng = total_interval(avg, count, tick=tick, quantum=quantum)
    if rng is None:
        return []
    lo, hi = rng
    q = max(1, int(quantum))
    out = list(range(lo, hi + 1, q))
    target = float(count) * float(avg)
    out.sort(key=lambda t: abs(t - target))
    return out[: max(0, int(limit))]


def snap(avg: float, count: int, *, tick: int | None = None, quantum: int = 1) -> int | None:
    """最可能的单个总额（离 ``count*avg`` 最近的格点）；无解返回 ``None``。"""
    got = candidates(avg, count, tick=tick, quantum=quantum, limit=1)
    return got[0] if got else None


def in_interval(total: int, interval: tuple[int, int] | None) -> bool:
    if interval is None:
        return True
    return interval[0] <= int(total) <= interval[1]


def clamp_to_lattice(total: int, *, quantum: int = 1) -> int:
    q = max(1, int(quantum))
    return int(round(int(total) / q) * q)


def describe(interval: tuple[int, int] | None) -> str:
    if interval is None:
        return "无可行总额"
    lo, hi = interval
    if lo == hi:
        return f"总额锁死 {lo:,}"
    return f"总额 {lo:,}–{hi:,}"
