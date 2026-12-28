"""Constraint-aware posterior valuation engine (the integrated brain).

Design goals (synthesised from the six repositories):
  * express uncertainty as a distribution, not a single optimistic number
    (Articulus: mean / P10..P90 / bins; LH0310: posterior & break-even);
  * never discount a strict lower bound (LLsetnow);
  * same-quality value decay prior and venue priors (cautious233);
  * explicit notes for constraints that are not applied yet (no silent ignoring);
  * cheap enough for a live loop: vectorised numpy, deterministic when seeded.

Method
------
1. Revealed items (exact id / outline / dashed single cell) are reduced to
   candidate pools: quality x category x shape, weighted by value decay.
2. Unknown area = 120 - revealed cells. Unknown item counts per quality come
   from equality clues (quality count / cells / total count / total cells),
   otherwise from venue prior and average catalogue footprint.
3. Sample revealed candidates and weighted unknown items in one vectorised MC.
4. Equality clues are applied exactly by conditioning (scale unknown values to
   the target for a quality / whole box; averages converted to targets).
   Remaining checks are rejection/validation filters.
5. Compute mean, quantiles, histogram bins, bounds, confidence and notes.
"""
from __future__ import annotations

import hashlib
import math
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Optional

import numpy as np

from .catalog import DEFAULT_CATALOG, Catalog
from .config import VENUE_RANK_COUNT_CAPS, OmniConfig, get_prior
from .models import (
    BOARD_CELLS, EFFECTIVE_BOARD_CELLS, QUALITIES, VENUES, BoardItem, Clue, Posterior, VenueRules,
)

QUANTILE_POINTS = (5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80, 85, 90, 95)

_KIND_TO_BUCKET = {
    "quality_count": "q_count", "quality_value": "q_value", "quality_cells": "q_cells",
    "quality_avg": "q_avg", "quality_max_value": "q_max_value",
    "category_count": "cat_count", "category_value": "cat_value", "category_cells": "cat_cells",
    "category_avg": "cat_avg", "category_max_value": "cat_max_value",
    "quality_category_count": "qc_count", "quality_category_value": "qc_value",
    "quality_category_cells": "qc_cells", "quality_category_avg": "qc_avg",
    "quality_category_max_value": "qc_max_value",
    "cell_count": "cell_count", "cell_value": "cell_value", "cell_cells": "cell_cells",
    "cell_avg": "cell_avg", "cell_max_value": "cell_max_value",
}


@dataclass
class ValuationRequest:
    venue: str
    board: list[BoardItem] = field(default_factory=list)
    clues: list[Clue] = field(default_factory=list)
    sims: int = 3000
    seed: Optional[int] = None
    prior_set: str = "cautious"

    def signature(self) -> str:
        board_sig = sorted(
            (b.r, b.c, b.h, b.w, b.quality or "-", b.category or "-", b.exact_id or 0, int(b.outline))
            for b in self.board
        )
        clue_sig = sorted(
            (c.kind, c.quality or "-", c.category or "-", c.value if c.value is not None else -1,
             c.cells if c.cells is not None else -1, c.source)
            for c in self.clues
        )
        raw = repr((self.venue, self.prior_set, self.sims, board_sig, clue_sig))
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _extract_constraints(clues: list[Clue]) -> dict[str, Any]:
    c: dict[str, Any] = {
        "q_count": {}, "q_value": {}, "q_cells": {}, "q_avg": {}, "q_max_value": {},
        "cat_count": {}, "cat_value": {}, "cat_cells": {}, "cat_avg": {}, "cat_max_value": {},
        "qc_count": {}, "qc_value": {}, "qc_cells": {}, "qc_avg": {}, "qc_max_value": {},
        "cell_count": {}, "cell_value": {}, "cell_cells": {}, "cell_avg": {}, "cell_max_value": {},
        "total_count": None, "total_value": None, "total_cells": None, "total_avg": None,
        "max_quality": None, "max_value": None,
        "applied": [], "ignored": [],
    }
    for clue in clues:
        k = clue.kind
        if k in ("unknown",):
            continue
        if k == "max_quality" and clue.quality in QUALITIES:
            cur = c["max_quality"]
            c["max_quality"] = clue.quality if cur is None or QUALITIES.index(clue.quality) > QUALITIES.index(cur) else cur
            c["applied"].append(f"最高品质={clue.quality}")
            continue
        if k == "max_value" and clue.value is not None:
            c["max_value"] = int(clue.value)
            c["applied"].append(f"最高价值={clue.value:,}（上限约束）")
            continue
        if k in ("total_count", "total_value", "total_cells", "total_avg") and clue.value is not None:
            c[k] = int(clue.value)
            c["applied"].append(f"{k}={clue.value:,}")
            continue
        if k.endswith("_max_value") and k not in ("max_value",):
            c["ignored"].append(f"{k}（Phase 3 支持）")
            continue

        bucket = _KIND_TO_BUCKET.get(k)
        if bucket is None:
            continue
        if bucket.startswith("q_") and bucket != "q_max_value":
            if clue.quality in QUALITIES and clue.value is not None:
                c[bucket][clue.quality] = int(clue.value)
                c["applied"].append(f"{k}:{clue.quality}={clue.value:,}")
            else:
                c["ignored"].append(clue.text or k)
        elif bucket.startswith("cat_"):
            c["ignored"].append(k)
        elif bucket.startswith("qc_"):
            c["ignored"].append(k)
        elif bucket.startswith("cell_"):
            c["ignored"].append(k)
        elif bucket == "q_max_value":
            c["ignored"].append(k)
    return c


class ValuationEngine:
    def __init__(self, catalog: Optional[Catalog] = None, cache_size: int = 128) -> None:
        self.catalog: Catalog = catalog or DEFAULT_CATALOG
        self._cache: "OrderedDict[str, Posterior]" = OrderedDict()
        self._cache_size = cache_size
        self._decay_cache: dict[tuple[str, str, str], np.ndarray] = {}
        self._cells_prior_cache: dict[tuple[str, str], float] = {}

    # ------------------------------------------------------------------ helpers
    def _quality_pool(self, q: str, alpha: float) -> tuple[np.ndarray, np.ndarray]:
        key = ("pool", q, str(alpha))
        if key not in self._decay_cache:
            prices = np.array([it.price for it in self.catalog.by_quality.get(q, [])], dtype=np.float64)
            if len(prices) == 0:
                return np.zeros(0), np.zeros(0)
            w = self.catalog.decay_weights(prices, alpha)
            self._decay_cache[key] = np.stack([prices, w])
        arr = self._decay_cache[key]
        return arr[0], arr[1]

    def _avg_cells_prior(self, venue: str, prior_set: str) -> float:
        key = (venue, prior_set)
        if key in self._cells_prior_cache:
            return self._cells_prior_cache[key]
        prior = get_prior(venue, prior_set)
        alpha = float(prior["alpha"])
        probs = self._normalized_probs(prior)
        prices = np.array([it.price for it in self.catalog.items], dtype=np.float64)
        cells = np.array([it.cells for it in self.catalog.items], dtype=np.float64)
        w = self.catalog.decay_weights(prices, alpha) * np.array([probs[it.quality] for it in self.catalog.items])
        avg = float((w * cells).sum() / max(w.sum(), 1e-12))
        self._cells_prior_cache[key] = avg
        return avg

    @staticmethod
    def _normalized_probs(prior: dict[str, Any]) -> dict[str, float]:
        raw = {q: max(1e-6, float(prior["tier_probs"].get(q, 0.0))) for q in QUALITIES}
        total = sum(raw.values())
        return {q: v / total for q, v in raw.items()}

    # ------------------------------------------------------------------ public
    def estimate(self, req: ValuationRequest) -> Posterior:
        req.sims = int(max(100, req.sims))
        sig = req.signature()
        if req.seed is None and sig in self._cache:
            self._cache.move_to_end(sig)
            return self._cache[sig]
        posterior = self._estimate(req, sig)
        if req.seed is None:
            self._cache[sig] = posterior
            while len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
        return posterior

    def clear_cache(self) -> None:
        self._cache.clear()

    # ------------------------------------------------------------------ core
    def _estimate(self, req: ValuationRequest, sig: str) -> Posterior:
        rules = VENUES[req.venue]
        prior = get_prior(req.venue, req.prior_set)
        alpha = float(prior["alpha"])
        probs = self._normalized_probs(prior)
        seeds = req.seed if req.seed is not None else int(sig[:8], 16)
        rng = np.random.default_rng(seeds)
        sims = req.sims

        notes: list[str] = []
        ignored: list[str] = []
        applied: list[str] = []
        conflicts: list[str] = []

        # ---- 1. revealed board analysis --------------------------------------
        rev_cells = 0
        rev_q_count: dict[str, int] = {q: 0 for q in QUALITIES}
        rev_q_cells: dict[str, int] = {q: 0 for q in QUALITIES}
        rev_q_min: dict[str, float] = {q: 0.0 for q in QUALITIES}
        rev_q_max: dict[str, float] = {q: 0.0 for q in QUALITIES}
        unknown_q_items_low = 0.0
        unknown_q_items_high = 0.0

        rev_sum = np.zeros(sims, dtype=np.float64)
        rev_q_sum: dict[str, np.ndarray] = {q: np.zeros(sims, dtype=np.float64) for q in QUALITIES}
        revealed_details: list[dict[str, Any]] = []

        for item in req.board:
            rev_cells += item.cells
            exact = self.catalog.by_id.get(item.exact_id) if item.exact_id is not None else None
            eff_q = exact.quality if exact is not None else item.quality
            cand, cnotes = self.catalog.candidates(
                quality=item.quality, category=item.category,
                shape=item.shape if item.outline else None,
                outline=item.outline, exact_id=item.exact_id,
            )
            if cnotes:
                notes.extend(f"盘面候选：{n}" for n in cnotes)
            prices = np.array([it.price for it in cand], dtype=np.float64)
            if len(prices) == 0:  # extremely defensive: use all quality items
                fallback_q = eff_q if eff_q in QUALITIES else "A"
                prices = np.array([it.price for it in self.catalog.by_quality[fallback_q]], dtype=np.float64)
                notes.append(f"候选池为空，回退 {fallback_q} 级全集")
            if len(prices) == 1:
                w = np.array([1.0])
            else:
                w = self.catalog.decay_weights(prices, alpha)
                if item.quality is None and exact is None:
                    # candidate pool spans qualities: weight by venue prior
                    cat_q = np.array([
                        probs.get(it.quality, 1e-6) for it in cand
                    ], dtype=np.float64) if len(cand) == len(prices) else np.ones(len(prices))
                    w = w * cat_q
                    w = w / w.sum()
            sampled = prices[rng.choice(len(prices), size=sims, p=w)]
            rev_sum += sampled
            if eff_q in QUALITIES:
                rev_q_count[eff_q] += 1
                rev_q_cells[eff_q] += item.cells
                rev_q_min[eff_q] += float(prices.min())
                rev_q_max[eff_q] += float(prices.max())
                rev_q_sum[eff_q] += sampled
            else:
                unknown_q_items_low += float(prices.min())
                unknown_q_items_high += float(prices.max())
            revealed_details.append({"r": item.r, "c": item.c, "q": eff_q, "candidate_n": int(len(prices))})

        if rev_cells > BOARD_CELLS:
            conflicts.append(f"已揭示占格 {rev_cells} > 棋盘 {BOARD_CELLS}，盘面识别可能重叠")
            rev_cells = BOARD_CELLS
        uncov_cells = max(0, EFFECTIVE_BOARD_CELLS - rev_cells)

        # ---- 2. constraints ------------------------------------------------
        cons = _extract_constraints(req.clues)
        applied.extend(cons["applied"])
        ignored.extend(cons["ignored"])
        for text in req.clues:
            if text.kind == "unknown":
                ignored.append(f"未解析线索: {text.text[:24]}")

        max_q = cons["max_quality"]
        allowed = {q: True for q in QUALITIES}
        if max_q is not None:
            for q in QUALITIES:
                if QUALITIES.index(q) > QUALITIES.index(max_q):
                    allowed[q] = False

        # ---- 3. unknown counts ----------------------------------------------
        avg_cells_prior = self._avg_cells_prior(req.venue, req.prior_set)
        k: dict[str, int] = {q: 0 for q in QUALITIES}
        constrained_q: set[str] = set()

        for q in QUALITIES:
            if q in cons["q_count"]:
                if allowed[q]:
                    target = max(0, int(cons["q_count"][q]) - rev_q_count[q])
                    if cons["q_count"][q] < rev_q_count[q]:
                        conflicts.append(f"{q} 级件数线索 {cons['q_count'][q]} < 已揭示 {rev_q_count[q]}")
                        target = 0
                    k[q] = target
                    constrained_q.add(q)
            elif q in cons["q_cells"] and allowed[q]:
                prices_q, wq = self._quality_pool(q, alpha)
                if len(prices_q):
                    cells_pool = np.array([it.cells for it in self.catalog.by_quality[q]], dtype=np.float64)
                    avg_c = float((wq * cells_pool).sum() / max(wq.sum(), 1e-12))
                    remain_cells = max(0, int(cons["q_cells"][q]) - rev_q_cells[q])
                    k[q] = int(round(remain_cells / max(avg_c, 1.0)))
                    constrained_q.add(q)
                    notes.append(f"{q} 级占格线索 → 估计未知件数 {k[q]}")

        # value + average clues together determine the item count of a quality
        for q in QUALITIES:
            if (allowed[q] and q not in constrained_q and q in cons["q_value"]
                    and q in cons["q_avg"] and cons["q_avg"][q] > 0):
                cnt_total = int(round(cons["q_value"][q] / cons["q_avg"][q]))
                k[q] = max(0, cnt_total - rev_q_count[q])
                constrained_q.add(q)
                notes.append(f"{q} 级总价值/均价线索 → 总件数 {cnt_total}")

        if cons["total_count"] is not None:
            n_total = max(0, int(cons["total_count"]) - len(req.board))
        elif cons["total_cells"] is not None:
            n_total = max(0, int(round((cons["total_cells"] - rev_cells) / max(avg_cells_prior, 1.0))))
        else:
            n_total = int(round(uncov_cells / max(avg_cells_prior, 1.0)))

        fixed = sum(k.values())
        if fixed > n_total:
            if cons["total_count"] is not None or cons["total_cells"] is not None:
                conflicts.append(f"品质件数推算 {fixed} 与整箱件数推算 {n_total} 不一致，采用较大值")
            n_total = fixed
        else:
            n_total = max(n_total, fixed)

        assigned = sum(k.values())
        remaining = max(0, int(n_total) - assigned)
        free_qs = [q for q in QUALITIES if allowed[q] and q not in constrained_q]
        # counts fixed by clues before the free part is distributed (used later
        # as the base of the per-simulation multinomial draw — no double count)
        k_constrained = dict(k)
        if remaining > 0 and free_qs:
            # largest remainder distribution proportional to venue prior
            weight = {q: probs[q] for q in free_qs}
            wsum = sum(weight.values()) or 1.0
            raw = {q: remaining * weight[q] / wsum for q in free_qs}
            base_alloc = {q: int(math.floor(raw[q])) for q in free_qs}
            left = remaining - sum(base_alloc.values())
            for q in sorted(free_qs, key=lambda x: raw[x] - base_alloc[x], reverse=True)[:left]:
                base_alloc[q] += 1
            for q, cnt in base_alloc.items():
                k[q] += cnt
        elif remaining > 0:
            notes.append("所有品质件数已被线索约束，剩余件数不再分配")

        # sanity caps (rank count ceilings)
        caps = VENUE_RANK_COUNT_CAPS[req.venue]
        for q in list(k):
            cap_total = caps.get(q)
            if cap_total is not None:
                cap_unknown = max(0, int(cap_total) - rev_q_count[q])
                if k[q] > cap_unknown:
                    notes.append(f"{q} 级未知件数 {k[q]} 超过场次安全上限 {cap_unknown}，已截断")
                    k[q] = cap_unknown
        total_unknown = sum(k.values())
        if total_unknown <= 0 and uncov_cells > 0:
            notes.append("线索推算未知件数为 0，但仍有未揭示格子（线索可能不完整）")

        # effective total-value / quality-value targets from averages
        q_value_eff: dict[str, int] = {q: int(v) for q, v in cons["q_value"].items()}
        for q, avg in cons["q_avg"].items():
            if q not in q_value_eff:
                cnt = rev_q_count[q] + k.get(q, 0)
                if cnt > 0:
                    q_value_eff[q] = int(round(avg * cnt))
                    notes.append(f"{q} 级均价线索 → 总价值目标 {q_value_eff[q]:,}")
        total_value_eff: Optional[int] = cons["total_value"]
        if total_value_eff is None and cons["total_avg"] is not None:
            cnt = len(req.board) + total_unknown
            if cnt > 0:
                total_value_eff = int(round(cons["total_avg"] * cnt))
                notes.append(f"整箱均价线索 → 总价值目标 {total_value_eff:,}（件数 {cnt}）")

        # ---- 4. unknown value sampling --------------------------------------
        # Quality counts of unconstrained qualities are themselves uncertain:
        # draw them from a multinomial per simulation (widens intervals honestly).
        k_arr: dict[str, np.ndarray] = {
            q: np.full(sims, float(k_constrained[q] if q in free_qs else k.get(q, 0)), dtype=np.float64)
            for q in QUALITIES
        }
        if remaining > 0 and free_qs:
            pv = np.array([probs[q] for q in free_qs], dtype=np.float64)
            pv = pv / max(pv.sum(), 1e-12)
            counts = rng.multinomial(int(remaining), pv, size=sims)
            for j, q in enumerate(free_qs):
                k_arr[q] = k_arr[q] + counts[:, j]

        u: dict[str, np.ndarray] = {q: np.zeros(sims, dtype=np.float64) for q in QUALITIES}
        u_min: dict[str, float] = {}
        u_max: dict[str, float] = {}
        for q in QUALITIES:
            prices_q, wq = self._quality_pool(q, alpha)
            if len(prices_q) == 0:
                u_min[q] = u_max[q] = 0.0
                continue
            u_min[q] = float(prices_q.min())
            u_max[q] = float(prices_q.max())
            maxk = int(k_arr[q].max()) if sims else 0
            if maxk > 0:
                draws = prices_q[rng.choice(len(prices_q), size=(sims, maxk), p=wq)]
                mask = np.arange(maxk)[None, :] < k_arr[q][:, None]
                u[q] = np.where(mask, draws, 0.0).sum(axis=1)

        invalid = np.zeros(sims, dtype=bool)

        # 4a. quality / category value targets (applied exactly when possible)
        for q, target in q_value_eff.items():
            revs = rev_q_sum[q]
            if k.get(q, 0) > 0:
                need = target - revs
                invalid |= need < 0
                scale = np.where(u[q] > 0, need / np.maximum(u[q], 1e-9), 0.0)
                u[q] = np.maximum(0.0, u[q] * np.where(invalid, 1.0, scale))
            else:
                tol = max(1.0, abs(target) * 0.005)
                invalid |= np.abs(revs - target) > tol
            if q not in cons["q_avg"]:
                notes.append(f"{q} 级总价值目标 {target:,} 已条件化")

        # 4b. whole-box total value target
        if total_value_eff is not None:
            rev_total_now = rev_sum + sum(u[q] for q in QUALITIES)
            need_total = total_value_eff - rev_sum
            unknown_now = rev_total_now - rev_sum
            bad = (need_total < 0) | (unknown_now <= 0.5)
            invalid |= bad
            factor = np.where(unknown_now > 0.5, need_total / np.maximum(unknown_now, 1e-9), 0.0)
            factor = np.where(bad, 1.0, factor)
            for q in QUALITIES:
                u[q] = np.maximum(0.0, u[q] * factor)
            notes.append(f"整箱总价值目标 {total_value_eff:,} 已条件化")
            # consistency check for quality targets
            for q, target in q_value_eff.items():
                tol = max(1.0, abs(target) * 0.01)
                invalid |= np.abs(rev_q_sum[q] + u[q] - target) > tol

        values_all = rev_sum + sum(u[q] for q in QUALITIES)

        # ---- 5. effective samples / confidence --------------------------------
        valid_sims = int((~invalid).sum())
        valid_rate = valid_sims / sims
        min_valid = max(30, int(0.01 * sims))
        used_fallback = False
        if valid_sims >= min_valid:
            values = values_all[~invalid]
        else:
            values = values_all
            used_fallback = True
            notes.append(f"有效样本仅 {valid_sims}/{sims}，回退到全样本并下调置信度")
        values = np.asarray(values, dtype=np.float64)

        score = 0
        if used_fallback or valid_sims < 100:
            score += 2
        if rev_cells < 15:
            score += 1
        if len(ignored) >= 2:
            score += 1
        if conflicts:
            score += 2
        if rev_cells == 0 and not req.clues:
            score = max(score, 3)
        if score >= 3:
            confidence = "low"
        elif score >= 1:
            confidence = "medium"
        else:
            confidence = "high"
        # An exact total-value clue pins the posterior to one value regardless of
        # other unmodelled clue kinds -> certainty is high (as long as not fallback).
        if total_value_eff is not None and not used_fallback and valid_sims >= min_valid:
            confidence = "high"

        # ---- 6. statistics ---------------------------------------------------
        mean = float(values.mean())
        std = float(values.std())
        quantiles = {f"P{p}": float(np.quantile(values, p / 100.0)) for p in QUANTILE_POINTS}

        vmin, vmax = float(values.min()), float(values.max())
        bin_size = float(rules.bid_step)
        if vmax - vmin > 40 * bin_size:
            bin_size = float(math.ceil(((vmax - vmin) / 40.0) / 10000.0) * 10000)
        if bin_size <= 0:
            bin_size = 1.0
        start_edge = math.floor(vmin / bin_size) * bin_size
        n_bins = max(1, int(math.ceil((vmax - start_edge) / bin_size)))
        n_bins = min(n_bins, 48)
        edges = start_edge + np.arange(n_bins + 1) * bin_size
        counts, _ = np.histogram(values, bins=edges)
        bins = [
            {"low": int(edges[i]), "high": int(edges[i + 1]), "prob": float(counts[i] / len(values))}
            for i in range(n_bins)
        ]

        below_start = float(np.mean(values < rules.opening_bid))

        # ---- 7. independent bounds ------------------------------------------
        low = 0.0
        high = 0.0
        for q in QUALITIES:
            if q in q_value_eff:
                low += float(q_value_eff[q])
                high += float(q_value_eff[q])
            else:
                low += rev_q_min[q] + k[q] * u_min.get(q, 0.0)
                high += rev_q_max[q] + k[q] * u_max.get(q, 0.0)
        low += unknown_q_items_low
        high += unknown_q_items_high
        if total_value_eff is not None:
            low = high = float(total_value_eff)
        if cons["max_value"] is not None:
            high = min(high, float(cons["max_value"]))
        if low > high:
            low, high = high, low
            notes.append("上下界在约束下交叉，已交换作为保守区间")

        benchmark = {
            "h1_recommended": int(round(0.88 * quantiles["P50"] / 50000.0) * 50000),
            "h2_stoploss": int(round(0.92 * quantiles["P25"] / 50000.0) * 50000),
        }

        # notes de-dup keeping order
        def _uniq(items: list[str]) -> list[str]:
            seen = set(); out = []
            for it in items:
                if it not in seen:
                    seen.add(it); out.append(it)
            return out

        det_notes = _uniq(notes)
        if ignored:
            det_notes.append("未参与重采样（Phase 3 计划支持）：" + "；".join(_uniq(ignored)[:6]))
        if conflicts:
            det_notes.append("线索/盘面冲突：" + "；".join(_uniq(conflicts)))

        return Posterior(
            mean=mean, std=std, quantiles=quantiles, bins=bins, below_start=below_start,
            sims=sims, valid_sims=valid_sims, valid_rate=valid_rate, confidence=confidence,
            low_bound=int(round(low)), high_bound=int(round(high)),
            revealed_value=float(rev_sum.mean()), revealed_cells=int(rev_cells),
            unknown_count=float(total_unknown), notes=det_notes, benchmark_lines=benchmark,
            values=values,
        )


DEFAULT_ENGINE = ValuationEngine()


def estimate(
    venue: str,
    board: list[BoardItem],
    clues: list[Clue],
    cfg: Optional[OmniConfig] = None,
    sims: Optional[int] = None,
    seed: Optional[int] = None,
    engine: Optional[ValuationEngine] = None,
) -> Posterior:
    cfg = cfg or OmniConfig()
    return (engine or DEFAULT_ENGINE).estimate(ValuationRequest(
        venue=venue, board=board, clues=clues,
        sims=sims or cfg.sims, seed=seed, prior_set=cfg.prior_set,
    ))
