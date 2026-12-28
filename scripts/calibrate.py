"""把 ``data/events.jsonl`` 汇总成"能不能开 timing_gate"的判断依据。

用法::

    D:\\python.exe scripts\\calibrate.py                 # 默认读插件 data/events.jsonl
    D:\\python.exe scripts\\calibrate.py --path X.jsonl --json

只读、只打印；读不到文件时说明原因并 exit 0（这是报告工具，不是闸门）。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))  # 扫描根：包 auction_omni 在父目录

from auction_omni.report import summarize  # noqa: E402  (需要先修 sys.path)


def _load(path: Path) -> tuple[list[dict], int]:
    rows: list[dict] = []
    bad = 0
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        print(f"读不到事件日志：{path}（{exc}）")
        return [], 0
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            bad += 1
            continue
        if isinstance(obj, dict):
            rows.append(obj)
        else:
            bad += 1
    return rows, bad


def _print_report(summary: dict, bad: int) -> None:
    print(f"事件总数：{summary['total_events']}（坏行 {bad}）")
    print("类型计数：" + ", ".join(f"{k}={v}" for k, v in summary["kinds"].items()))

    cd = summary["countdown"]
    print(
        f"\n倒计时：样本 {cd['samples']}，缺失 {cd['missing']}（{cd['missing_rate']:.1%}），"
        f"中位 {cd['median']}"
    )
    if cd["hist"]:
        print("  分布：" + ", ".join(f"{k}s×{v}" for k, v in cd["hist"].items()))
    if cd["missing_rate"] >= 0.3:
        print("  ! 缺失率 ≥30%：不要开 timing_gate（一半回合会走「读不到 → 放行」）")
    elif cd["samples"] == 0:
        print("  ! 一条倒计时都没读到：先确认 ROI_COUNTDOWN 在当前分辨率下对不对")

    tm = summary["timing"]
    print(f"\n出手时机：决策轮 {tm['decisions']}，推迟 {tm['defer']}")
    if tm["deferred_seconds"]:
        print(f"  推迟时的读数：{tm['deferred_seconds'][:20]}")

    print("\n各段耗时（ms）：")
    for stage, row in summary["perf"]["stages"].items():
        print(f"  {stage:<8} n={row['n']:<4} p50={row['p50']:<7} p95={row['p95']:<7} max={row['max']}")
    total = summary["perf"]["total"]
    print(f"  {'total':<8} n={total['n']:<4} p50={total['p50']:<7} p95={total['p95']}")

    if summary["guard_blocks"]:
        print("\n护栏拦截：")
        for reason, count in summary["guard_blocks"].items():
            print(f"  {reason}: {count}")


def main() -> int:
    ap = argparse.ArgumentParser(description="汇总 events.jsonl，判断 timing_gate 是否可以打开")
    ap.add_argument("--path", default=str(ROOT / "auction_omni" / "data" / "events.jsonl"))
    ap.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    args = ap.parse_args()

    rows, bad = _load(Path(args.path))
    summary = summarize(rows)
    if args.json:
        print(json.dumps({"summary": summary, "bad_lines": bad}, ensure_ascii=False, indent=2))
        return 0
    _print_report(summary, bad)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
