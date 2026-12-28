"""盒值概率分布（蒙特卡洛）。

预测能力的天花板不是"一个估值"，而是"一个分布"：出价决策真正需要的是
`P(盒值 ≥ 出价)`，而不是中点。这里给策略层提供均值/分位/分箱概率。

模型结构（三项先验 + 两类硬约束 + 一类软权重）：

1. **采样池先验**：每件物品的权重 = 品质先验 × 1 / (占格^0.35 × (单价/1e5)^α)。
   占格与单价越高的件被抽中的概率越低——两者共同决定了"盒子通常长什么样"。
2. **盒结构**：富豪场常规盒目标占格取三角分布 (84, 96, 110)，逐件抽到达标；
   另有 6% 概率是退化盒（≤4 件），但一旦盘面已揭示 ≥5 件就不可能是退化盒。
3. **价值盘混合**：常规盒先按 low/mid/high（0.66/0.12/0.22）抽一个盘，
   各盘有自己的品质先验——高价值盘里 S/Z 明显更多。
4. **硬约束**：品质/品类件数、品质/品类总价——总价用"扣掉采样和、加上线索值"精确替换。
5. **软约束**：均价/每格均价/总额线索按对数高斯似然给样本加权（不淘汰样本，
   避免把"线索可能记错"当成"样本不可能"）。

参数取自公开的富豪场校准（43 局结算 + 权益盘直播 21 局），写在 `PRIORS`/`PLATES`/`BOX`
里，全部可覆写；`scripts/calibrate_probability.py` 用上游公开示例做对照。
"""

from __future__ import annotations

import json
import math
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping, Sequence

try:  # 允许 `python auction_omni/probability.py` 这种直接跑法
    from . import lattice
except ImportError:  # pragma: no cover
    import lattice  # type: ignore[no-redef]

__all__ = [
    "Clue",
    "Distribution",
    "Item",
    "Reveal",
    "Venue",
    "load_items",
    "simulate",
    "RICH",
]

QUALITY_ORDER = ("C", "B", "A", "S", "Z")


@dataclass(frozen=True)
class Venue:
    """场次参数。目前只有富豪场有校准数据，其它场次不要猜。"""

    name: str
    unit: int  # 步长
    start_bid: int  # 起拍价
    priors: Mapping[str, float]
    alpha: float
    p_degenerate: float
    cells: tuple[int, int, int]  # 三角分布 (min, mode, max)
    plates: Mapping[str, Mapping[str, float]]
    plate_weights: Mapping[str, float]


RICH = Venue(
    name="rich",
    unit=500_000,
    start_bid=600_000,
    priors={"C": 0.130, "B": 0.128, "A": 0.373, "S": 0.326, "Z": 0.043},
    alpha=0.14,
    p_degenerate=0.06,
    cells=(84, 96, 110),
    plates={
        "low": {"C": 0.180, "B": 0.220, "A": 0.420, "S": 0.170, "Z": 0.010},
        "mid": {"C": 0.150, "B": 0.190, "A": 0.400, "S": 0.240, "Z": 0.020},
        "high": {"C": 0.045, "B": 0.065, "A": 0.295, "S": 0.510, "Z": 0.085},
    },
    plate_weights={"low": 0.66, "mid": 0.12, "high": 0.22},
)

SMALL_N_WEIGHTS = (0.10, 0.40, 0.20, 0.15, 0.15)  # N=0..4，退化盒用
EMPTY_BOX_VALUE = 300


@dataclass(frozen=True)
class Item:
    id: int
    name: str
    q: str
    c: str
    w: int
    h: int
    p: int

    @property
    def cells(self) -> int:
        return max(1, self.w * self.h)


def load_items(path: Path | None = None) -> tuple[Item, ...]:
    """读图鉴。缺字段的条目直接丢弃，不猜。"""
    if path is None:
        path = Path(__file__).resolve().parent / "assets" / "auction-catalog.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    rows = raw.get("items") if isinstance(raw, dict) else raw
    out: list[Item] = []
    for row in rows or ():
        try:
            out.append(
                Item(
                    id=int(row["id"]),
                    name=str(row.get("name") or ""),
                    q=str(row["quality"]),
                    c=str(row["category"]),
                    w=int(row["width"]),
                    h=int(row["height"]),
                    p=int(row["value"]),
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    return tuple(out)


@dataclass(frozen=True)
class Reveal:
    """一件已知物品。字段按"你确实看到的"填，缺的就是未知。"""

    x: int = 0
    y: int = 0
    w: int = 0
    h: int = 0
    q: str | None = None
    c: str | None = None
    name: str | None = None
    partial: bool = False

    @property
    def cells(self) -> int:
        return 0 if self.partial else max(0, self.w * self.h)


@dataclass(frozen=True)
class Clue:
    """数值类线索。`kind` ∈ quality_value/quality_count/category_value/category_count/avg。"""

    kind: str
    value: float
    quality: str | None = None
    category: str | None = None
    cells: int | None = None
    per_cell: bool = False  # avg 的变体：线索给的是"每格均价"而不是"每件均价"


@dataclass(frozen=True)
class Distribution:
    mean: float
    median: float
    quantiles: Mapping[str, float]
    bins: tuple[Mapping[str, float], ...]
    below_start: float
    unit: int
    start_bid: int
    sims: int
    n: int
    degenerate_rate: float
    tightened: bool = False
    tight_fail: float = 0.0
    intervals: tuple[tuple[str, str, int, int], ...] = ()

    def cdf(self, value: float) -> float:
        """P(盒值 < value)。"""
        if not self.bins or value <= self.bins[0]["from"]:
            return self.below_start
        total = self.below_start
        for b in self.bins:
            if value <= b["from"]:
                break
            if value >= b["to"]:
                total += b["prob"]
            else:
                span = b["to"] - b["from"]
                total += b["prob"] * (value - b["from"]) / span if span else b["prob"]
        return min(1.0, total)

    def prob_at_least(self, value: float) -> float:
        """P(盒值 ≥ value) —— 出价决策真正要的那个数。"""
        return max(0.0, 1.0 - self.cdf(value))

    def summary(self) -> dict:
        return {
            "mean": round(self.mean),
            "median": round(self.median),
            "p10": round(self.quantiles["P10"]),
            "p25": round(self.quantiles["P25"]),
            "p50": round(self.quantiles["P50"]),
            "p75": round(self.quantiles["P75"]),
            "p90": round(self.quantiles["P90"]),
            "below_start": round(self.below_start, 4),
            "sims": self.sims,
            "degenerate_rate": round(self.degenerate_rate, 4),
            "tightened": self.tightened,
            "tight_fail": round(self.tight_fail, 4),
        }

    def bins_above(self, threshold: float, top: int = 5) -> list[dict]:
        rows = [b for b in self.bins if b["to"] > threshold and b["prob"] > 0]
        rows.sort(key=lambda b: b["prob"], reverse=True)
        return [{"from": b["from"], "to": b["to"], "prob": round(b["prob"], 4)} for b in rows[:top]]


def _triangular(rng: random.Random, lo: float, mode: float, hi: float) -> float:
    if hi <= lo:
        return lo
    f = (mode - lo) / (hi - lo)
    u = rng.random()
    if u < f:
        return lo + math.sqrt(u * (hi - lo) * (mode - lo))
    return hi - math.sqrt((1 - u) * (hi - lo) * (hi - mode))


def _sampler(items: Sequence[Item], prior: Mapping[str, float], alpha: float):
    """按 (品质先验 / 占格^0.35 / 单价^α) 归一化出累积分布。

    先按品质归一化，再算每件权重——这样"盘子"只改变品质构成，
    件数由占格目标决定，不会因为池子里高价件多就自动膨胀。
    """
    norm = {q: 0.0 for q in QUALITY_ORDER}
    factors: list[float] = []
    for it in items:
        f = 1.0 / (
            math.pow(it.cells, 0.35) * math.pow(max(1000, it.p) / 100_000.0, alpha)
        )
        factors.append(f)
        norm[it.q] = norm.get(it.q, 0.0) + f
    cdf: list[float] = []
    acc = 0.0
    for it, f in zip(items, factors):
        n = norm.get(it.q) or 1.0
        acc += (prior.get(it.q, 0.0) * f) / n
        cdf.append(acc)
    total = acc or 1.0

    def sample(rng: random.Random) -> Item:
        u = rng.random() * total
        lo, hi = 0, len(cdf) - 1
        while lo < hi:
            mid = (lo + hi) // 2
            if cdf[mid] < u:
                lo = mid + 1
            else:
                hi = mid
        return items[lo]

    return sample


def _avg_clue_logweight(items: Sequence[Item], value: float, clues: Sequence[Clue]) -> float:
    """软约束：按答案似然给整个样本加权，而不是直接淘汰。"""
    logw = 0.0
    for clue in clues:
        if clue.kind == "avg":
            if clue.per_cell:
                total_cells = sum(it.cells for it in items) or 1
                mu = value / total_cells
                sigma = max(500.0, 0.15 * clue.value)
                logw -= 0.5 * math.pow((mu - clue.value) / sigma, 2)
                continue
            members = [
                it
                for it in items
                if (clue.cells is None or it.cells == clue.cells)
                and (clue.category is None or it.c == clue.category)
                and (clue.quality is None or it.q == clue.quality)
            ]
            if not members:
                logw -= 3.0
                continue
            mu = sum(it.p for it in members) / len(members)
            sigma = max(5000.0, 0.25 * clue.value)
        else:
            continue
            logw -= 0.5 * math.pow((mu - clue.value) / sigma, 2)
    return logw


def _hard_intervals(
    clues: Sequence[Clue],
    quantum: Mapping[int, int],
    pool: Sequence[Item] = (),
) -> list[tuple[str, str, tuple[int, int]]]:
    """把"均价 + 件数"这类线索折成总额的**整数区间**。

    只有当该组的件数已知（品质件数/品类件数线索）时才做——件数未知时总额本来就该
    发散，硬套区间会把分布做窄，那是自欺。总价线索（`quality_value`/`category_value`）
    已经把总额钉死，同组不再重复套区间。
    """
    counts_q = {c.quality: max(0, int(c.value)) for c in clues if c.kind == "quality_count"}
    counts_c = {c.category: max(0, int(c.value)) for c in clues if c.kind == "category_count"}
    exact_q = {c.quality for c in clues if c.kind == "quality_value"}
    exact_c = {c.category for c in clues if c.kind == "category_value"}

    out: list[tuple[str, str, tuple[int, int]]] = []

    def feasible(interval: tuple[int, int], values: Sequence[int], count: int) -> bool:
        """区间必须与"这一组可能达到的总额范围"相交，否则这条线索与图鉴矛盾。

        不做这一步的后果实测过：A×6 均价 120 万推出总额 719.4–720.6 万，而 A 池最高
        60 万、6 件上限 360 万——区间根本可达不到，100% 修复失败后整体降级，
        白跑一轮还看不出原因。
        """
        if not values or count <= 0:
            return False
        vals = sorted(values)
        # 采样是**有放回**的（同一个图鉴条目可以重复出现在一个盒子里），
        # 所以可达范围是 count×min … count×max，而不是"取不同的 n 件"。
        lo_pool = count * vals[0]
        hi_pool = count * vals[-1]
        return not (interval[1] < lo_pool or interval[0] > hi_pool)

    def effective_quantum(values: Sequence[int], fallback: int) -> int:
        return max(1, int(fallback), lattice.gcd_many(values))

    for clue in clues:
        if clue.kind != "avg" or clue.per_cell:
            continue
        if clue.quality and clue.quality in counts_q and clue.quality not in exact_q:
            count = counts_q[clue.quality]
            if count <= 0:
                continue
            values = [it.p for it in pool if it.q == clue.quality]
            q_eff = effective_quantum(values, quantum.get(lattice.quality_key(clue.quality), 1))
            iv = lattice.total_interval(clue.value, count, quantum=q_eff)
            if iv is not None and feasible(iv, values, count):
                out.append(("q", clue.quality, iv))
        elif clue.category and clue.category in counts_c and clue.category not in exact_c:
            count = counts_c[clue.category]
            if count <= 0:
                continue
            values = [it.p for it in pool if it.c == clue.category]
            q_eff = effective_quantum(values, 1)
            iv = lattice.total_interval(clue.value, count, quantum=q_eff)
            if iv is not None and feasible(iv, values, count):
                out.append(("c", clue.category, iv))
    return out


def _fit_group(
    group_pool: Sequence[Item],
    n: int,
    lo: int,
    hi: int,
    rng: random.Random,
    *,
    tries: int = 64,
) -> list[Item] | None:
    """在组池里凑出 n 件、总额落在 [lo, hi] 的组合；凑不出返回 ``None``。

    做法是"留最后一件补差"：先随机取 n-1 件，再看有没有一件正好把总额补进窗口。
    因为窗口通常只有一到两个格点宽（实测 A 品质 quantum=500、窗口 500），
    单件补差命中率远高于逐件随机换。
    """
    if n <= 0 or not group_pool:
        return None
    by_value = {it.p: it for it in group_pool}
    ordered = sorted(by_value.items())
    target = (lo + hi) / (2.0 * n)  # 每件该长什么样；先按它取 n-1 件，最后一件补差
    by_target = sorted(group_pool, key=lambda it: abs(it.p - target))
    span = max(1, tries)
    for attempt in range(span):
        # 候选带宽逐步放宽：先只在目标附近取，取不到再放大，避免一上来就抽到极端件
        width = 4 + int(len(by_target) * (attempt / span))
        band = by_target[: max(1, min(len(by_target), width))]
        picks = [band[rng.randrange(len(band))] for _ in range(n - 1)]
        base = sum(p.p for p in picks)
        lo_need, hi_need = lo - base, hi - base
        cands = [it for value, it in ordered if lo_need <= value <= hi_need]
        if cands:
            picks.append(cands[rng.randrange(len(cands))])
            return picks
    return None


def _enforce_totals(
    chosen: list[Item],
    intervals: Sequence[tuple[str, str, tuple[int, int]]],
    pool: Sequence[Item],
    rng: random.Random,
    *,
    attempts: int = 24,
) -> list[str]:
    """把样本的组总额拧进区间：只在**同品质同品类**内换件，件数约束不受影响。

    返回没能满足的组（形状 ``q:A``）；空列表表示全部满足。换不动就如实上报，
    不假装满足——上层据此决定是否整体降级。
    """
    failed: list[str] = []
    if not intervals:
        return failed
    for dim, key, (lo, hi) in intervals:
        attr = "q" if dim == "q" else "c"
        idxs = [i for i, it in enumerate(chosen) if getattr(it, attr) == key]
        if not idxs:
            failed.append(f"{dim}:{key}")
            continue
        cur = sum(chosen[i].p for i in idxs)
        if lo <= cur <= hi:
            continue
        group_pool = [it for it in pool if getattr(it, attr) == key]
        rebuilt = _fit_group(group_pool, len(idxs), lo, hi, rng, tries=max(8, attempts * 2))
        if rebuilt is None:
            failed.append(f"{dim}:{key}")
            continue
        for slot, new in zip(idxs, rebuilt):
            chosen[slot] = new
    return failed


def _simulate_box(
    rng: random.Random,
    items: Sequence[Item],
    venue: Venue,
    *,
    pre_cells: int,
    revealed_count: int,
    slots: Sequence[tuple[str | None, str | None, int]],
    clues: Sequence[Clue],
    intervals: Sequence[tuple[str, str, tuple[int, int]]] = (),
) -> tuple[int, int, bool, tuple[str, ...]]:
    """抽一个盒子，返回 (盒值, 件数, 是否退化盒)。

    `slots` = 半揭示件：(品质, 品类, 占格) —— 品质/品类已知但价值未知，
    按对应子池抽样，而不是拍一个组均值。
    """
    quality_value = {c.quality: c.value for c in clues if c.kind == "quality_value"}
    category_value = {c.category: c.value for c in clues if c.kind == "category_value"}
    quality_count = {c.quality: int(c.value) for c in clues if c.kind == "quality_count"}
    category_count = {c.category: int(c.value) for c in clues if c.kind == "category_count"}

    forced_regular = revealed_count >= 5 or sum(quality_count.values()) > 4
    p_deg = 0.0 if forced_regular else venue.p_degenerate

    chosen: list[Item] = []
    degenerate = False

    if rng.random() < p_deg:
        degenerate = True
        w = SMALL_N_WEIGHTS[revealed_count:] or (1.0,)
        total_w = sum(w) or 1.0
        u = rng.random() * total_w
        n = len(w) - 1
        acc = 0.0
        for i, wi in enumerate(w):
            acc += wi
            if u < acc:
                n = i
                break
        n = n + revealed_count
        for _ in range(n):
            chosen.append(_sampler(items, venue.priors, venue.alpha)(rng))
    else:
        target = max(0, int(round(_triangular(rng, *venue.cells))) - pre_cells)

        def make_plate_sampler():
            u2 = rng.random()
            cum = 0.0
            plate = "low"
            for name in ("low", "mid", "high"):
                cum += venue.plate_weights.get(name, 0.0)
                if u2 < cum:
                    plate = name
                    break
            return _sampler(items, venue.plates.get(plate, venue.priors), venue.alpha)

        sampler = make_plate_sampler()
        cells = 0
        guard = 0
        while cells < target and guard < 400:
            it = sampler(rng)
            chosen.append(it)
            cells += it.cells
            guard += 1

    # 半揭示件：按子池抽样（价值未知，别把组均值当成已知）
    for q, c, cells in slots:
        pool = [it for it in items if (q is None or it.q == q) and (c is None or it.c == c)]
        chosen.append(pool[rng.randrange(len(pool))] if pool else chosen[0] if chosen else items[0])

    # 件数硬约束：多了删、少了补
    for clue_map, key in ((category_count, "c"), (quality_count, "q")):
        for want_key, want in clue_map.items():
            have = [it for it in chosen if getattr(it, key) == want_key]
            if len(have) > want:
                drop = len(have) - want
                kept: list[Item] = []
                for it in chosen:
                    if drop and getattr(it, key) == want_key:
                        drop -= 1
                        continue
                    kept.append(it)
                chosen = kept
            elif len(have) < want:
                pool = [it for it in items if getattr(it, key) == want_key] or list(items)
                for _ in range(want - len(have)):
                    chosen.append(pool[rng.randrange(len(pool))])

    # 整数区间收紧：在算总额之前把组总额拧进可行格点（含件数约束不变）
    tight_failed: tuple[str, ...] = ()
    if intervals and chosen:
        tight_failed = tuple(_enforce_totals(chosen, intervals, items, rng))

    value = float(sum(it.p for it in chosen)) if chosen else float(EMPTY_BOX_VALUE)

    # 总价硬约束：扣掉采样和、加上线索值
    for q, target_value in quality_value.items():
        value += target_value - sum(it.p for it in chosen if it.q == q)
    for c, target_value in category_value.items():
        value += target_value - sum(it.p for it in chosen if it.c == c)

    if not chosen:
        value = float(EMPTY_BOX_VALUE)
    n_items = len(chosen)
    return max(0, int(round(value))), n_items, degenerate, tight_failed


def _weighted_quantile(pairs: list[tuple[float, float]], p: float) -> float:
    pairs.sort(key=lambda x: x[0])
    total = sum(w for _, w in pairs) or 1.0
    acc = 0.0
    target = p * total
    for value, w in pairs:
        acc += w
        if acc >= target:
            return value
    return pairs[-1][0]


def simulate(
    *,
    reveals: Sequence[Reveal] = (),
    clues: Sequence[Clue] | None = (),
    items: Sequence[Item] | None = None,
    venue: Venue = RICH,
    sims: int = 4000,
    seed: int = 42,
    max_bins: int = 64,
    extra_cells: int = 0,
    extra_value: float = 0.0,
) -> Distribution:
    """跑蒙特卡洛，返回分箱分布。`sims` 越大越稳（20000 下两次调用均值差约 ±1%）。

    `extra_cells` / `extra_value` 是**粗粒度**入口：只知道"盘面上已亮多少格、已经
    能看到多少价值"，拿不到每件物品的身份时用它（这些格从盒子的目标占格里扣除、
    价值直接计入）。精确到件的信息请走 `reveals`。
    """
    clues = tuple(clues or ())
    pool_all = tuple(items) if items is not None else load_items()
    if not pool_all:
        raise ValueError("图鉴为空，无法估值")

    by_name = {it.name: it for it in pool_all if it.name}
    known_ids: set[int] = set()
    known_value = 0.0
    pre_cells = 0
    slots: list[tuple[str | None, str | None, int]] = []
    counted = 0

    for rev in reveals:
        if rev.name and rev.name in by_name:
            it = by_name[rev.name]
            known_ids.add(it.id)
            known_value += it.p
            pre_cells += it.cells
            counted += 1
        elif rev.partial and not rev.w and not rev.h:
            slots.append((rev.q, rev.c, 0))
            counted += 1
        else:
            slots.append((rev.q, rev.c, max(0, rev.w * rev.h)))
            pre_cells += max(0, rev.w * rev.h)
            counted += 1

    pre_cells += max(0, int(extra_cells))
    known_value += float(extra_value)

    pool = tuple(it for it in pool_all if it.id not in known_ids) or pool_all
    rng = random.Random(seed)
    quantum = lattice.derive_quantum(pool_all)
    intervals = _hard_intervals(clues, quantum, pool)
    covered = {(d, k) for d, k, _ in intervals}
    soft = [
        c
        for c in clues
        if c.kind == "avg"
        and not (
            (c.quality is not None and ("q", c.quality) in covered)
            or (c.category is not None and ("c", c.category) in covered)
        )
    ]

    raw: list[tuple[float, float]] = []  # (盒值, 对数似然)
    degenerate = 0
    active = list(intervals)
    checked = 0
    failed = 0
    n_sims = max(1, sims)
    for _ in range(n_sims):
        # 修不进去就整体关掉：宁可回到软权重，也不要一半样本带着"未满足"冒充精确
        if active and checked >= 200 and failed / max(1, checked) > 0.5:
            active = []
        value, _n_items, is_deg, tight_failed = _simulate_box(
            rng,
            pool,
            venue,
            pre_cells=pre_cells,
            revealed_count=counted,
            slots=slots,
            clues=clues,
            intervals=active,
        )
        if active:
            checked += 1
            if tight_failed:
                failed += 1
        total = float(value + int(known_value))
        logw = _avg_clue_logweight(pool, total, soft) if soft else 0.0
        if is_deg:
            degenerate += 1
        raw.append((total, logw))

    # softmax 归一：减最大对数似然再取指数。线索再多也不会全体下溢成 0；
    # 若一条线索都没命中任何样本（logw 全为 -inf），退回等权而不是输出 0。
    best = max((lw for _, lw in raw), default=0.0)
    if not math.isfinite(best):
        best = 0.0
    samples = [(v, math.exp(lw - best)) for v, lw in raw]
    if not any(w > 0 for _, w in samples):
        samples = [(v, 1.0) for v, _ in raw]

    values = [v for v, _ in samples]
    mean = sum(v * w for v, w in samples) / (sum(w for _, w in samples) or 1.0)
    quantiles = {
        f"P{int(p * 100)}": round(_weighted_quantile(list(samples), p)) for p in (0.1, 0.25, 0.5, 0.75, 0.9)
    }

    # 分箱：以起拍价为原点、步长为宽
    unit = venue.unit
    start = venue.start_bid
    below = sum(1 for v in values if v < start) / len(values)
    counts: dict[int, int] = {}
    for v in values:
        if v < start:
            continue
        idx = (v - start) // unit
        counts[idx] = counts.get(idx, 0) + 1
    total_sims = len(values)
    peak = max(values) if values else start
    bins: list[dict] = []
    horizon = start + unit * max_bins
    for idx in range(0, max_bins):
        lo = start + idx * unit
        if lo > peak and idx > 0:
            break
        c = counts.get(idx, 0)
        if lo > horizon:
            break
        bins.append(
            {
                "from": lo,
                "to": lo + unit,
                "count": c,
                "prob": c / total_sims,
            }
        )

    return Distribution(
        mean=mean,
        median=quantiles["P50"],
        quantiles=quantiles,
        bins=tuple(bins),
        below_start=below,
        unit=unit,
        start_bid=start,
        sims=total_sims,
        n=len(samples),
        degenerate_rate=degenerate / total_sims if total_sims else 0.0,
        tightened=bool(active),
        tight_fail=(failed / checked) if checked else 0.0,
        intervals=tuple((d, k, lo, hi) for d, k, (lo, hi) in active),
    )
