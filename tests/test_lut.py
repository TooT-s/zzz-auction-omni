"""查表判据：最近档命中、坏表回退、构建结果单调（格数越多、剩余可值越少）。"""

from __future__ import annotations

import json

from auction_omni import lut


def test_build_and_lookup_small():
    table = lut.build(step=60, sims=120, seed=3)
    rows = lut.rows_of(table)
    assert [r["cells"] for r in rows] == [0, 60, 120]
    hit = lut.lookup(table, 55)
    assert hit is not None and hit.cells == 60
    # 已亮的格越多，剩余部分越不值钱
    assert rows[0]["p50"] > rows[1]["p50"] >= rows[2]["p50"]


def test_missing_or_broken_table_returns_empty(tmp_path):
    assert lut.load(tmp_path / "nope.json") == {}
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert lut.load(bad) == {}
    assert lut.lookup({}, 40) is None
    assert lut.lookup({"rows": "nope"}, 40) is None


def test_save_load_roundtrip(tmp_path):
    table = {"version": 1, "rows": [{"cells": 0, "mean": 1, "p25": 1, "p50": 1, "p75": 1, "sims": 1}]}
    path = lut.save(table, tmp_path / "t.json")
    assert json.loads(path.read_text(encoding="utf-8"))["rows"][0]["cells"] == 0
    assert lut.lookup(lut.load(path), 10).cells == 0
