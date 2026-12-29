"""逐局复盘 CLI：把 events.jsonl 变成一局一局的 Markdown 复盘。

    python scripts/match_review.py                 # 最近 3 局
    python scripts/match_review.py --limit 0       # 全部
    python scripts/match_review.py --write         # 同时写 plugin_data/matches/<id>.md
    python scripts/match_review.py --watch         # 每 20s 扫一次，新结束的局自动写文件
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLUGIN_DIR = HERE.parent
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

from match_review import parse_events, review_text, to_record, render  # noqa: E402

DEFAULT_DATA = Path(r"D:\zzz\plugin_data\auction_omni")


def _load(events_path: Path):
    if not events_path.exists():
        return []
    with events_path.open("r", encoding="utf-8", errors="replace") as fh:
        return parse_events(fh.readlines())


def _write(matches, out_dir: Path) -> list:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for idx, m in enumerate(matches, 1):
        if not m.match_id:
            continue
        target = out_dir / f"{m.match_id}.md"
        target.write_text(render(m, idx), encoding="utf-8")
        written.append(target)
    return written


def _stale(m, seconds: float) -> bool:
    """最后一笔事件距今超过 seconds 就当成这一局已经结束（挂机中断也算）。"""

    if not m.ended:
        return False  # 还没结束就没有"多久没动静"可言
    try:
        ts = datetime.strptime(str(m.ended)[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False
    return (datetime.now() - ts).total_seconds() > seconds


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="逐局复盘")
    ap.add_argument("--events", default=str(DEFAULT_DATA / "events.jsonl"))
    ap.add_argument("--limit", type=int, default=3, help="0=全部")
    ap.add_argument("--write", action="store_true", help="写 matches/<match_id>.md")
    ap.add_argument("--watch", action="store_true", help="轮询模式")
    ap.add_argument("--interval", type=float, default=20.0)
    args = ap.parse_args(argv)

    events_path = Path(args.events)
    out_dir = events_path.parent / "matches"

    if args.watch:
        seen = set()
        print(f"[match_review] watch {events_path} -> {out_dir}", flush=True)
        while True:
            try:
                matches = _load(events_path)
                if args.limit > 0:
                    matches = matches[-args.limit:]
                last_idx = len(matches) - 1
                for idx, m in enumerate(matches):
                    if not m.match_id or m.match_id in seen:
                        continue
                    # 一局「算结束」的三种情况：读到真值 / 后面已经开了新局 / 90 秒没动静。
                    # 只等 settled 会漏掉「动画没停就崩了」的局，而那种局最需要复盘。
                    closed = m.settled or idx < last_idx or _stale(m, 90.0)
                    if not closed:
                        continue
                    seen.add(m.match_id)
                    try:
                        _write([m], out_dir)
                        print(render(m, len(seen)), flush=True)
                    except Exception as one_exc:  # 单局渲染失败不能拖垮整个监听
                        print(f"[match_review] 第 {m.match_id} 局渲染失败：{one_exc!r}", flush=True)
            except Exception as exc:  # 复盘失败不能影响挂机
                print(f"[match_review] 跳过一轮：{exc!r}", flush=True)
            time.sleep(max(2.0, args.interval))
        return 0

    matches = _load(events_path)
    if args.limit > 0:
        matches = matches[-args.limit:]
    print(review_text(matches))
    if args.write:
        for p in _write(matches, out_dir):
            print(f"written: {p}")
    else:
        print(f"（共 {len(matches)} 局；加 --write 可落盘到 {out_dir}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
