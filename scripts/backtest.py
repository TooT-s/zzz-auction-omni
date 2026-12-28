"""离线回放账本，对比策略。

用法（在插件目录下）：

    python scripts/backtest.py --data <plugin_data/zzz_auction_omni>
    python scripts/backtest.py --data ... --json

只读 journal / intents，不启动游戏、不联网、不改任何文件。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# 扫描根：包 auction_omni 位于插件目录的上一级（一条龙也只用 ensure_sys_path(扫描根)）
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from auction_omni import backtest  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="拍卖大亨账本离线回放")
    ap.add_argument("--data", required=True, help="plugin_data 目录（含 journal/ 与 intents.jsonl）")
    ap.add_argument("--json", action="store_true", help="输出 JSON 而不是表格")
    args = ap.parse_args()

    data = Path(args.data)
    journal = data / "journal"
    if journal.is_dir():
        candidates = sorted(journal.glob("*.jsonl")) or sorted(journal.rglob("*.jsonl"))
    else:
        candidates = [journal]
    if not candidates or not any(p.exists() for p in candidates):
        print(f"没有找到账本：{journal}", file=sys.stderr)
        return 2

    buckets = {}
    for path in candidates:
        for style, result in backtest.replay(path, intents_path=data / "intents.jsonl").items():
            merged = buckets.setdefault(style, backtest.RoundResult(style=style))
            merged.matches += result.matches
            merged.wins += result.wins
            merged.net += result.net
            merged.seconds += result.seconds
            merged.anomalies += result.anomalies

    if args.json:
        print(json.dumps([r.as_payload() for r in backtest.rank(buckets)],
                         ensure_ascii=False, indent=2))
    else:
        print(backtest.report(buckets))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
