"""盒值分布命令行：JSON 进、分布出。

    python scripts/probability.py input.json          # 摘要 + 概率最高几档
    python scripts/probability.py input.json --bins   # 附完整分箱

输入格式（`reveals` / `clues` 都可以只给一部分）：

    {
      "reveals": [
        {"name": "封存资料·黑水基地"},
        {"q": "S", "c": "音像文件", "w": 2, "h": 1, "x": 3, "y": 0},
        {"q": "Z", "partial": true}
      ],
      "clues": [
        {"type": "qualityValue",  "quality": "S", "value": 3860000},
        {"type": "qualityCount",  "quality": "Z", "value": 2},
        {"type": "categoryValue", "category": "音像文件", "value": 725200},
        {"type": "avg", "cells": 2, "value": 144542.31}
      ],
      "sims": 4000,
      "seed": 42
    }

`clues` 里认不出的 `type` 会被忽略（并在输出里列出），不猜。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))  # 扫描根：auction_omni 包在父目录

from auction_omni import probability as P  # noqa: E402

_KIND_MAP = {
    "qualityValue": "quality_value",
    "qualityCount": "quality_count",
    "categoryValue": "category_value",
    "categoryCount": "category_count",
    "avg": "avg",
}


def _reveals(rows) -> list[P.Reveal]:
    out = []
    for row in rows or ():
        out.append(
            P.Reveal(
                x=int(row.get("x") or 0),
                y=int(row.get("y") or 0),
                w=int(row.get("w") or 0),
                h=int(row.get("h") or 0),
                q=row.get("q") or None,
                c=row.get("c") or None,
                name=row.get("name") or None,
                partial=bool(row.get("partial")),
            )
        )
    return out


def _clues(rows, unknown: list[str]) -> list[P.Clue]:
    out = []
    for row in rows or ():
        kind = _KIND_MAP.get(str(row.get("type") or ""))
        if kind is None:
            unknown.append(str(row.get("type")))
            continue
        value = row.get("value")
        per_cell = False
        if value is None and row.get("perCell") is not None:
            value = row.get("perCell")
            per_cell = True
        if value is None:
            value = row.get("avg")
        try:
            value = float(value)
        except (TypeError, ValueError):
            unknown.append(str(row.get("type")))
            continue
        out.append(
            P.Clue(
                kind=kind,
                value=value,
                quality=row.get("quality") or None,
                category=row.get("category") or None,
                cells=row.get("cells"),
                per_cell=per_cell,
            )
        )
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="盒值分布（富豪场）")
    parser.add_argument("input", help="输入 JSON 路径")
    parser.add_argument("--bins", action="store_true", help="打印完整分箱")
    parser.add_argument("--sims", type=int, default=0, help="覆盖输入里的 sims")
    parser.add_argument("--json", action="store_true", help="只输出 JSON")
    args = parser.parse_args(argv)

    raw = json.loads(Path(args.input).read_text(encoding="utf-8"))
    unknown: list[str] = []
    clues = _clues(raw.get("clues"), unknown)
    dist = P.simulate(
        reveals=_reveals(raw.get("reveals")),
        clues=clues,
        sims=args.sims or int(raw.get("sims") or 4000),
        seed=int(raw.get("seed") or 42),
    )

    payload = {
        "summary": dist.summary(),
        "p_win_at_start": round(dist.prob_at_least(dist.start_bid), 4),
        "bins": [
            {"from": b["from"], "to": b["to"], "prob": round(b["prob"], 4)} for b in dist.bins
        ],
        "ignored_clues": unknown,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    s = payload["summary"]
    print(f"均值 {s['mean']:,}  中位 {s['median']:,}  P10 {s['p10']:,}  P90 {s['p90']:,}")
    print(f"起拍价以下概率 {s['below_start']:.2%}   退化盒占比 {s['degenerate_rate']:.1%}")
    print(f"P(盒值 ≥ 起拍价) = {payload['p_win_at_start']:.1%}")
    top = sorted((b for b in dist.bins if b["prob"] > 0), key=lambda b: b["prob"], reverse=True)[:5]
    print("最高概率档：" + "  ".join(f"{b['from']:,}~{b['to']:,} ({b['prob']:.1%})" for b in top))
    if unknown:
        print("忽略的线索类型：" + ", ".join(sorted(set(unknown))))
    if args.bins:
        for b in dist.bins:
            bar = "#" * int(round(b["prob"] * 100))
            print(f"{b['from']:>10,}~{b['to']:>10,}  {b['prob']:6.2%}  {bar}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
