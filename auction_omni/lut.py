"""查表：把"只知道亮了几格、还没有任何线索"的分布预计算成表，运行时零 MC。

为什么只按**格数**建表，而不按"线索组合"：

* 线索组合的取值是连续的（均价可以是任意整数），按组合建表的键空间无穷大；
  真要查表就得先量化线索，而量化误差（实测 ±1 个 tick 就能挪动总额几十万）
  比表内插值的误差还大。
* 但"线索还没解析出来"这一档是刚需：此时只有盘面格数，分布完全由先验决定，
  一次 MC（0.6s）换一张表（查表 &lt;1ms）是纯赚。

用法：`python scripts/build_lut.py` 生成 `assets/lut_rich.json`；运行时 `lookup()`
命中就用，未命中或文件损坏返回 ``None``，调用方回退到 ``probability.simulate``。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Mapping, Sequence

STEP = 4  # 每 4 格一档：120 格 / 4 = 31 行，覆盖全场


@dataclass(frozen=True)
class Row:
    cells: int
    mean: int
    p25: int
    p50: int
    p75: int
    sims: int


def build(*, step: int = STEP, sims: int = 500, seed: int = 7, venue=None) -> dict:
    """跑一遍全格数档的先验 MC，返回可直接 `json.dump` 的表。"""
    from . import probability as prob

    venue = venue or prob.RICH
    rows: list[dict] = []
    for cells in range(0, 121, max(1, step)):
        dist = prob.simulate(extra_cells=cells, sims=sims, seed=seed, venue=venue)
        q = dist.quantiles
        rows.append(
            asdict(
                Row(
                    cells=cells,
                    mean=int(round(dist.mean)),
                    p25=int(q["P25"]),
                    p50=int(q["P50"]),
                    p75=int(q["P75"]),
                    sims=dist.sims,
                )
            )
        )
    return {
        "version": 1,
        "venue": getattr(venue, "name", "rich"),
        "unit": getattr(venue, "unit", 500_000),
        "step": max(1, step),
        "rows": rows,
    }


def lookup(table: Mapping[str, object] | None, cells: int) -> Row | None:
    """按格数取最近档；表为空/坏掉返回 ``None``（调用方必须回退）。"""
    if not table:
        return None
    rows = table.get("rows")
    if not isinstance(rows, list) or not rows:
        return None
    want = max(0, int(cells))
    best: Mapping[str, object] | None = None
    best_gap: int | None = None
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        try:
            gap = abs(int(row["cells"]) - want)
        except (KeyError, TypeError, ValueError):
            continue
        if best_gap is None or gap < best_gap:
            best_gap = gap
            best = row
    if best is None:
        return None
    try:
        return Row(
            cells=int(best["cells"]),
            mean=int(best["mean"]),
            p25=int(best["p25"]),
            p50=int(best["p50"]),
            p75=int(best["p75"]),
            sims=int(best.get("sims", 0)),
        )
    except (KeyError, TypeError, ValueError):
        return None


def save(table: Mapping[str, object], path: str | Path) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(table, ensure_ascii=False, indent=1), encoding="utf-8")
    return target


def load(path: str | Path) -> dict:
    """读表；文件不存在或不是合法 JSON 一律返回 ``{}``（视为没有表）。"""
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def default_path() -> Path:
    return Path(__file__).resolve().parent / "assets" / "lut_rich.json"


def rows_of(table: Mapping[str, object] | None) -> Sequence[Mapping[str, object]]:
    rows = (table or {}).get("rows")
    return tuple(r for r in rows if isinstance(r, Mapping)) if isinstance(rows, list) else ()
