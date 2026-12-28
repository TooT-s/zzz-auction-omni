"""预测可信度台账：每局结算都回头问"我当初的预测准不准"。

没有这一层，估值永远停在一开始的先验上：猜错了也没人记账，下一局照旧。
做法很土但有效——按字段记 ``预测 vs 实际``，用命中率算一个 0.0–1.0 的权重，
再把权重乘回估值区间宽度（``shrink``）。预测越不准，区间越宽，报价越保守。
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional


@dataclass(frozen=True)
class Prediction:
    match_id: str
    field_name: str
    predicted: float
    actual: Optional[float] = None
    ts: float = field(default_factory=time.time)

    @property
    def error_ratio(self) -> Optional[float]:
        if self.actual is None or not self.predicted:
            return None
        return abs(self.actual - self.predicted) / abs(self.predicted)

    def as_dict(self) -> dict[str, Any]:
        return {"match_id": self.match_id, "field": self.field_name,
                "predicted": self.predicted, "actual": self.actual, "ts": self.ts}


class TruthLedger:
    """追加式预测台账。每行一条，可随时重算权重（不需要读全量历史以外的东西）。"""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else None
        self.rows: list[Prediction] = []
        if self.path and self.path.exists():
            self._load()

    # ------------------------------------------------------------------ 写
    def record(self, prediction: Prediction) -> None:
        self.rows.append(prediction)
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(prediction.as_dict(), ensure_ascii=False) + "\n")

    def settle(self, match_id: str, actual: dict[str, float]) -> int:
        """结算一局：把该局未结算的预测补上实际值。返回补齐的条数。

        台账是追加式的，所以"补齐"用新行表示（同一 match_id+field 后来的行覆盖前面的）。
        """
        filled = 0
        for key, value in actual.items():
            pending = [r for r in self.rows
                       if r.match_id == match_id and r.field_name == key and r.actual is None]
            if not pending:
                continue
            last = pending[-1]
            self.record(Prediction(last.match_id, last.field_name, last.predicted, float(value)))
            filled += 1
        return filled

    # ------------------------------------------------------------------ 读
    def _latest(self) -> dict[tuple[str, str], Prediction]:
        out: dict[tuple[str, str], Prediction] = {}
        for row in self.rows:
            out[(row.match_id, row.field_name)] = row
        return out

    def accuracy(self, field_name: str, *, tolerance: float = 0.25) -> Optional[float]:
        """命中率：误差比例 ≤ tolerance 记命中；没有样本返回 None（不是 0）。"""
        graded = [r for r in self._latest().values()
                  if r.field_name == field_name and r.error_ratio is not None]
        if not graded:
            return None
        hits = sum(1 for r in graded if r.error_ratio <= tolerance)
        return hits / len(graded)

    def weight(self, field_name: str, *, floor: float = 0.3) -> float:
        """可信度权重，落在 [floor, 1.0]。样本不足时给 0.5（不知道就别太自信）。"""
        acc = self.accuracy(field_name)
        if acc is None:
            return 0.5
        return max(floor, min(1.0, acc * 1.2))

    def shrink(self, lo: int, hi: int, field_name: str) -> tuple[int, int]:
        """按可信度收窄/放宽区间：可信度高→向中值收，低→向两侧放。"""
        if hi <= lo:
            return lo, hi
        w = self.weight(field_name)
        mid = (lo + hi) // 2
        half = int((hi - lo) / 2 * (1.0 - w))
        return max(0, mid - half), mid + half

    def summary(self) -> dict[str, Any]:
        fields = sorted({r.field_name for r in self.rows})
        latest = self._latest()
        return {
            "rows": len(self.rows),
            "settled": sum(1 for r in latest.values() if r.actual is not None),
            "fields": {f: {"accuracy": self.accuracy(f), "weight": self.weight(f)} for f in fields},
        }

    def _load(self) -> None:
        assert self.path is not None
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                raw = json.loads(line)
                self.rows.append(Prediction(
                    match_id=str(raw["match_id"]), field_name=str(raw["field"]),
                    predicted=float(raw["predicted"]),
                    actual=None if raw.get("actual") is None else float(raw["actual"]),
                    ts=float(raw.get("ts") or 0.0),
                ))
            except (KeyError, TypeError, ValueError):
                continue
