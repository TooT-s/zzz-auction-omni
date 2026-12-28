"""按文件抓取单个仓库的源码（为大仓库兜底）。

用途：某些仓库的 tar.gz 在本机网络上会稳定超时（curl exit=28），但 GitHub
的 trees/contents API 仍可用。本脚本先取 git tree（一次请求拿到全量清单），
再按扩展名与体积挑选源码逐个下载，**跳过二进制与模型权重**——我们要的是
能力和算法，不是它们的资产。

用法：
    D:/python.exe scripts/fetch_partial.py <owner/repo> [--dest DIR] [--max-bytes N] [--all]
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

socket.setdefaulttimeout(30)
UA = {"User-Agent": "auction-omni-fetch/1.0"}
CODE_EXT = {
    ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".vue", ".html", ".css",
    ".md", ".json", ".yml", ".yaml", ".toml", ".cfg", ".ini", ".txt", ".sql",
    ".qml", ".ui", ".sh", ".bat", ".ps1", ".rs", ".go", ".java", ".kt",
}


def _req(url: str, token: str | None, accept: str = "application/vnd.github+json") -> bytes:
    headers = dict(UA)
    headers["Accept"] = accept
    if token:
        headers["Authorization"] = f"token {token}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=45) as resp:
        return resp.read()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("repo")
    ap.add_argument("--dest", default=r"C:\Users\20484\WorkBuddy\2026-12-28-upstream")
    ap.add_argument("--max-bytes", type=int, default=400_000)
    ap.add_argument("--all", action="store_true", help="连二进制也抓（谨慎）")
    ap.add_argument("--token", default=os.environ.get("GH_TOKEN") or None)
    args = ap.parse_args()

    repo = args.repo
    name = repo.split("/")[1]
    out = Path(args.dest) / name
    out.mkdir(parents=True, exist_ok=True)

    meta = json.loads(_req(f"https://api.github.com/repos/{repo}", args.token))
    branch = meta.get("default_branch") or "main"
    tree = json.loads(_req(
        f"https://api.github.com/repos/{repo}/git/trees/{branch}?recursive=1", args.token))
    blobs = [t for t in tree.get("tree", []) if t.get("type") == "blob"]
    print(f"{repo}: branch={branch} truncated={tree.get('truncated')} blobs={len(blobs)}", flush=True)

    picked, skipped_big, skipped_bin = [], [], []
    for b in blobs:
        size = int(b.get("size") or 0)
        ext = Path(b["path"]).suffix.lower()
        if not args.all and ext not in CODE_EXT:
            skipped_bin.append((b["path"], size))
            continue
        if size > args.max_bytes:
            skipped_big.append((b["path"], size))
            continue
        picked.append((b["path"], size))

    print(f"  下载 {len(picked)} 个源码文件；跳过二进制 {len(skipped_bin)}、超大 {len(skipped_big)}", flush=True)
    total = 0
    fails = 0
    for path, size in picked:
        url = (f"https://api.github.com/repos/{repo}/contents/"
               + urllib.parse.quote(path) + f"?ref={branch}")
        target = out / path
        target.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(1, 4):
            try:
                data = _req(url, args.token, accept="application/vnd.github.raw")
                target.write_bytes(data)
                total += len(data)
                break
            except Exception as exc:
                if attempt == 3:
                    fails += 1
                    print(f"  ! {path}: {type(exc).__name__}: {exc}", flush=True)
                else:
                    time.sleep(2 * attempt)

    print(f"  完成：{len(picked) - fails}/{len(picked)} 个文件，{total // 1024} KiB", flush=True)
    if skipped_big:
        print("  超大文件（未下载）：" + ", ".join(f"{p}({s // 1024}K)" for p, s in skipped_big[:8]), flush=True)
    top = sorted({p.split("/")[0] for p, _ in [(b["path"], b.get("size")) for b in blobs]})
    print("  顶层目录/文件：" + ", ".join(top[:20]), flush=True)
    return 0 if fails == 0 else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
