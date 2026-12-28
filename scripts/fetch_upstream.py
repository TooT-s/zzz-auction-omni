"""抓取六个仓库的最新源码（不依赖 git 通道）。

为什么不用 git：本机到 github.com 的 git 通道会被间歇性重置；api.github.com 与
codeload 走 HTTPS 正常。本脚本只用标准库（urllib + tarfile），因此不受 schannel
吊销检查问题影响，也不需要 gh CLI。

用法：
    D:/python.exe scripts/fetch_upstream.py [--dest DIR]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import sys
import tarfile
import time
import urllib.request
from pathlib import Path

# 硬超时：没有它，一次半死不活的 TLS 读能把整批拖到十几分钟（实测卡在第 2 个仓库 8 分钟）
socket.setdefaulttimeout(30)
RETRIES = 3
RETRY_SLEEP = 4.0

REPOS = [
    "LS-plan/zzz-auction-afk",
    "LLsetnow/ZenlessZoneZero-Auction-Advisor",
    "sr420r/auction-tycoon-zzz",
    "cautious233/zzz-auction-predictor",
    "ArticulusTemporis/zzz-auction-tycoon-predictor",
    "LH0310/zzz-auction-viewer",
]

UA = {"User-Agent": "auction-omni-fetch/1.0", "Accept": "application/vnd.github+json"}


def _get_json(url: str, token: str | None) -> dict:
    headers = dict(UA)
    if token:
        headers["Authorization"] = f"token {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _download(url: str, out: Path, token: str | None) -> int:
    headers = dict(UA)
    if token:
        headers["Authorization"] = f"token {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=180) as resp, out.open("wb") as fh:
        total = 0
        while True:
            chunk = resp.read(1 << 20)
            if not chunk:
                break
            fh.write(chunk)
            total += len(chunk)
    return total


def _clean_dir(path: Path) -> None:
    if not path.exists():
        return
    for p in sorted(path.rglob("*"), reverse=True):
        if p.is_file() or p.is_symlink():
            p.unlink()
        elif p.is_dir():
            p.rmdir()


def _fetch_one(repo: str, dest: Path, token: str | None) -> str:
    """带重试地抓一个仓库；返回一行人工可核对的摘要。"""
    name = repo.split("/")[1]
    last_exc: Exception | None = None
    for attempt in range(1, RETRIES + 1):
        t0 = time.time()
        try:
            meta = _get_json(f"https://api.github.com/repos/{repo}", token)
            branch = meta.get("default_branch") or "main"
            pushed = meta.get("pushed_at") or ""
            commits = _get_json(f"https://api.github.com/repos/{repo}/commits?per_page=1", token)
            head = commits[0]["sha"] if commits else ""
            head_date = commits[0]["commit"]["committer"]["date"] if commits else ""
            head_msg = (commits[0]["commit"]["message"].splitlines() or [""])[0] if commits else ""

            tar_path = dest / f"{name}.tar.gz"
            size = _download(
                f"https://codeload.github.com/{repo}/tar.gz/refs/heads/{branch}",
                tar_path,
                token,
            )
            if size <= 0:
                raise RuntimeError("tarball 为 0 字节")
            out_dir = dest / name
            _clean_dir(out_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            with tarfile.open(tar_path, "r:gz") as tf:
                members = tf.getmembers()
                root = members[0].name.split("/")[0] if members else ""
                for m in members:
                    rel = m.name[len(root) + 1:] if m.name.startswith(root + "/") else m.name
                    if not rel:
                        continue
                    m.name = rel
                    tf.extract(m, out_dir, filter="data")
            files = [p for p in out_dir.rglob("*") if p.is_file()]
            code = [p for p in files if p.suffix in {".py", ".js", ".ts", ".tsx", ".html", ".vue", ".json", ".md", ".yml", ".yaml"}]
            loc = 0
            for p in code:
                try:
                    loc += p.read_text(encoding="utf-8", errors="ignore").count("\n")
                except OSError:
                    pass
            return (
                f"{name}: branch={branch} head={head[:10]} head_date={head_date} pushed_at={pushed} "
                f"files={len(files)} code_files={len(code)} loc={loc} tar={size // 1024}KiB "
                f"({int(time.time() - t0)}s) try={attempt} msg={head_msg[:60]}"
            )
        except Exception as exc:  # 单仓失败不拖累其它
            last_exc = exc
            print(f"  ! {name} 第 {attempt} 次失败：{type(exc).__name__}: {exc}", flush=True)
            if attempt < RETRIES:
                time.sleep(RETRY_SLEEP * attempt)
    raise RuntimeError(f"{name} 连续 {RETRIES} 次失败：{type(last_exc).__name__}: {last_exc}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dest", default=r"C:\Users\20484\WorkBuddy\2026-12-28-upstream")
    ap.add_argument("--token", default=os.environ.get("GH_TOKEN") or None)
    ap.add_argument("--only", default="", help="只抓这些仓库名（逗号分隔，子串匹配）")
    args = ap.parse_args()

    dest = Path(args.dest)
    dest.mkdir(parents=True, exist_ok=True)
    # 清掉 0 字节残留（上一次被 kill 时的半成品）
    for tar in dest.glob("*.tar.gz"):
        if tar.stat().st_size == 0:
            tar.unlink()
    rows: list[str] = []
    failures: list[str] = []

    for repo in REPOS:
        if args.only and not any(k.strip().lower() in repo.lower() for k in args.only.split(",") if k.strip()):
            continue
        print(f"→ {repo}", flush=True)
        try:
            line = _fetch_one(repo, dest, args.token)
            print("  ✓ " + line, flush=True)
            rows.append(line)
        except Exception as exc:
            failures.append(str(exc))

    print("=== 最新源码抓取结果 ===")
    for r in rows:
        print(r)
    if failures:
        print("\n=== 失败 ===")
        for f in failures:
            print(f)
    return 0 if rows else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
