"""355-item auction catalog with venue-aware candidate filtering.

Data: omni/data/catalog.json (fields i/n/c/q/p/w/h) sourced from the MIT-licensed
ArticulusTemporis/zzz-auction-tycoon-predictor catalog (355 items, 3.4.0 values).
The catalog is factual game data; see data/README.md for attribution.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Optional

import numpy as np

from .models import CatalogItem

DATA_DIR = Path(__file__).resolve().parent / "data"
DEFAULT_CATALOG_PATH = DATA_DIR / "catalog.json"


class Catalog:
    def __init__(self, items: Optional[Iterable[CatalogItem]] = None, path: Optional[Path] = None) -> None:
        if items is None:
            raw = json.loads(Path(path or DEFAULT_CATALOG_PATH).read_text(encoding="utf-8-sig"))
            items = [
                CatalogItem(
                    id=int(x["i"]), name=str(x["n"]), category=str(x["c"]), quality=str(x["q"]),
                    price=int(x["p"]), w=int(x["w"]), h=int(x["h"]),
                )
                for x in raw
            ]
        self.items: list[CatalogItem] = list(items)
        self.by_id: dict[int, CatalogItem] = {it.id: it for it in self.items}
        self.by_quality: dict[str, list[CatalogItem]] = {q: [] for q in "CBASZ"}
        for it in self.items:
            self.by_quality.setdefault(it.quality, []).append(it)
        self.by_category: dict[str, list[CatalogItem]] = {}
        for it in self.items:
            self.by_category.setdefault(it.category, []).append(it)
        self.shapes: set[tuple[int, int]] = {it.shape for it in self.items}

    def filter(
        self,
        quality: Optional[str] = None,
        category: Optional[str] = None,
        shape: Optional[tuple[int, int]] = None,
    ) -> list[CatalogItem]:
        """Filter by quality/category/footprint. ``shape`` is normalized (max, min)."""
        norm_shape = None
        if shape is not None and shape[0] > 0 and shape[1] > 0:
            norm_shape = (max(shape), min(shape))
        out = []
        for it in self.items:
            if quality is not None and it.quality != quality:
                continue
            if category is not None and it.category != category:
                continue
            if norm_shape is not None and it.shape != norm_shape:
                continue
            out.append(it)
        return out

    def candidates(
        self,
        quality: Optional[str] = None,
        category: Optional[str] = None,
        shape: Optional[tuple[int, int]] = None,
        outline: bool = True,
        exact_id: Optional[int] = None,
    ) -> tuple[list[CatalogItem], list[str]]:
        """Return candidates with graceful relaxation; second value = relaxation notes."""
        notes: list[str] = []
        if exact_id is not None and exact_id in self.by_id:
            return [self.by_id[exact_id]], notes
        if exact_id is not None:
            notes.append(f"图鉴无 id={exact_id}，回退到候选池")
        shape_arg = shape if outline else None
        cand = self.filter(quality=quality, category=category, shape=shape_arg)
        if not cand and shape_arg is not None:
            cand = self.filter(quality=quality, category=category)
            if cand:
                notes.append("尺寸匹配为空，放宽尺寸约束")
        if not cand and category is not None:
            cand = self.filter(quality=quality, shape=shape_arg)
            if cand:
                notes.append("品类匹配为空，放宽品类约束")
        if not cand and quality is not None:
            cand = self.filter(category=category, shape=shape_arg)
            if cand:
                notes.append("品质匹配为空，放宽品质约束")
        if not cand:
            cand = self.filter(shape=shape_arg) or self.filter()
            notes.append("候选池多次回退，估值不确定性上升")
        return cand, notes

    @staticmethod
    def decay_weights(prices: np.ndarray, alpha: float) -> np.ndarray:
        """Same-quality inverse value decay: expensive items are rarer."""
        w = (100000.0 / np.maximum(1000.0, prices.astype(np.float64))) ** float(alpha)
        return w / w.sum()


DEFAULT_CATALOG = Catalog()
