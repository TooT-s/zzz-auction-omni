"""生成"无线索先验"查表：`python scripts/build_lut.py [--sims 500] [--out ...]`。

产出的表给运行时用：盘面只解析出格数、线索还没读到时，查表代替 MC（&lt;1ms vs 0.6s）。
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # 扫描根：auction_omni 包在父目录

from auction_omni import lut  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="构建盒值查表")
    ap.add_argument("--sims", type=int, default=500, help="每档 MC 次数（默认 500）")
    ap.add_argument("--step", type=int, default=lut.STEP, help="格数步长（默认 4）")
    ap.add_argument("--out", default=str(lut.default_path()), help="输出路径")
    args = ap.parse_args(argv)

    t0 = time.time()
    table = lut.build(step=args.step, sims=args.sims)
    path = lut.save(table, args.out)
    rows = lut.rows_of(table)
    print(f"rows={len(rows)} step={args.step} sims={args.sims} -> {path}")
    if rows:
        first, last = rows[0], rows[-1]
        print(f"  cells={first['cells']}: p25={first['p25']:,} p50={first['p50']:,} p75={first['p75']:,}")
        print(f"  cells={last['cells']}: p25={last['p25']:,} p50={last['p50']:,} p75={last['p75']:,}")
    print(f"耗时 {time.time() - t0:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
