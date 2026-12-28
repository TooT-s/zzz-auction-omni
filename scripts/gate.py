#!/usr/bin/env python3
"""一条命令跑完三道闸：编译 → 测试 → 契约校验。

设计要点（为什么不是 shell 脚本）：
* Windows 与 GitHub Actions 的 Linux 都要能跑，所以用 Python，不写 .ps1/.sh 两份；
* **cwd 必须离开插件目录**：`python -m pytest` 在插件目录里跑会把 site-packages 挤出
  `sys.path`（实测报 `No module named pytest`），所以统一切到临时目录再用绝对路径；
* 闸门只认**退出码**，不解析 pytest 的文案；唯一例外是测试条数（`MIN_TESTS`），
  因为"少了一批测试仍然 exit=0"是这道闸最容易被悄悄绕过的方式。

用法：
    python scripts/gate.py                 # 全跑（需要能 import pytest）
    python scripts/gate.py --no-validate   # 只跑编译 + 测试
    python scripts/gate.py --min-tests 90  # 提高条数门槛
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIN_TESTS = 199  # 与 README 的「期望 199 passed」同源；加测试时一起改

#: 设置弹窗检查要用带 PySide6 的解释器（pytest 那套 Python 里没有 Qt）。
QT_PYTHON_DEFAULT = r"D:\zzz\.venv\Scripts\python.exe"
# 不参与编译检查的目录：缓存与外部产物
SKIP_DIRS = {"__pycache__", ".git", ".venv", "node_modules", "engine_lab"}


def _env() -> dict:
    env = dict(os.environ)
    # 包名的根是扫描根（插件目录的上一级）：一条龙也只用 ensure_sys_path(扫描根)，
    # 闸门必须与真实启动一致，否则这里绿、真机 import 失败。
    env["PYTHONPATH"] = str(ROOT.parent) + os.pathsep + env.get("PYTHONPATH", "")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def step_compile() -> None:
    files = [
        p
        for p in ROOT.rglob("*.py")
        if not any(part in SKIP_DIRS for part in p.parts)
    ]
    bad: list[str] = []
    for path in files:
        try:
            # 用内置 compile() 而不是 py_compile：后者必须写 .pyc，
            # Windows 上指向 os.devnull 会抛 FileExistsError（实测），
            # 而且写 .pyc 会弄脏工作树——闸门不许改被 git 跟踪的状态。
            compile(path.read_bytes(), str(path), "exec")
        except (SyntaxError, ValueError) as exc:
            where = f":{exc.lineno}" if getattr(exc, "lineno", None) else ""
            bad.append(f"{path.relative_to(ROOT)}{where}: {getattr(exc, 'msg', exc)}")
    print(f"[1/5] 编译 {len(files)} 个文件：{'OK' if not bad else f'{len(bad)} 个失败'}")
    for line in bad:
        print(f"      ! {line}")
    if bad:
        raise SystemExit(1)


def step_tests(min_tests: int) -> None:
    with tempfile.TemporaryDirectory() as cwd:
        cmd = [sys.executable, "-m", "pytest", str(ROOT / "tests"), "-q", "-p", "no:cacheprovider"]
        # encoding 必须显式给：Windows 的 locale 是 GBK，而子进程按 PYTHONIOENCODING=utf-8 输出，
        # 不写就会在 reader 线程里抛 UnicodeDecodeError（实测把 stdout 吞成空串，
        # 于是条数解析永远是 0 —— 闸门会以"测试少了"的名义误报）。
        proc = subprocess.run(
            cmd, cwd=cwd, env=_env(), capture_output=True, text=True,
            encoding="utf-8", errors="replace",
        )
    tail = [l for l in (proc.stdout or "").splitlines() if l.strip()][-3:]
    passed = 0
    m = re.search(r"(\d+) passed", proc.stdout or "")
    if m:
        passed = int(m.group(1))
    print(f"[2/5] 测试：exit={proc.returncode} 通过 {passed} 条（门槛 {min_tests}）")
    for line in tail:
        print(f"      {line.strip()}")
    if proc.returncode != 0:
        raise SystemExit(proc.returncode)
    if passed < min_tests:
        print(f"      ! 通过条数低于门槛：少了 {min_tests - passed} 条（测试被删或被跳？）")
        raise SystemExit(3)


def step_validate() -> None:
    with tempfile.TemporaryDirectory() as cwd:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "validate.py")],
            cwd=cwd,
            env=_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    out = (proc.stdout or "").strip().splitlines()
    verdict = [l for l in out if "通过" in l or "失败" in l][-1:] or [""]
    print(f"[3/5] 契约校验：exit={proc.returncode} {verdict[0].strip()}")
    if proc.returncode != 0:
        for line in out[-12:]:
            print(f"      {line.strip()}")
        raise SystemExit(proc.returncode)


def step_settings_page(qt_python: str) -> None:
    """设置弹窗的"卡片值 == 配置值"。没有 Qt 就明说 skip，**不假装通过**。"""
    script = ROOT / "scripts" / "check_settings_page.py"
    if not script.exists():
        print("[4/5] 设置弹窗：skip（缺 scripts/check_settings_page.py）")
        return
    if not Path(qt_python).exists():
        print(f"[4/5] 设置弹窗：skip（没有 Qt 解释器 {qt_python}）")
        return
    proc = subprocess.run(
        [qt_python, str(script)],
        cwd=str(ROOT),
        env=_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    out = (proc.stdout or "").strip().splitlines()
    last = [l for l in out if l.startswith("核对") or l.startswith("RESULT") or l.startswith("[skip]")]
    print(f"[4/5] 设置弹窗：exit={proc.returncode} {' / '.join(l.strip() for l in last[-2:])}")
    if proc.returncode == 2:
        return  # 环境不满足：skip，且已经在输出里写明了原因
    if proc.returncode != 0:
        for line in out[-12:]:
            print(f"      {line.strip()}")
        raise SystemExit(proc.returncode)


def step_discovery(qt_python: str) -> None:
    """一条龙的发现判据：目录名==APP_ID、第一层有 factory/const、工厂类定义在 factory 模块里。

    这是"会不会被列进插件管理页"的唯一判据。缺 Qt 就 skip，且明说原因。
    """
    script = ROOT / "scripts" / "check_onedragon_discovery.py"
    if not script.exists():
        print("[5/5] 一条龙发现：skip（缺 scripts/check_onedragon_discovery.py）")
        return
    if not Path(qt_python).exists():
        print(f"[5/5] 一条龙发现：skip（没有依赖齐全的解释器 {qt_python}）")
        return
    proc = subprocess.run(
        [qt_python, str(script)],
        cwd=str(ROOT),
        env=_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    out = (proc.stdout or "").strip().splitlines()
    last = [l for l in out if l.startswith("[结果]") or l.startswith("[问题]")]
    print(f"[5/5] 一条龙发现：exit={proc.returncode} {' / '.join(l.strip() for l in last[-2:])}")
    if proc.returncode == 2:
        return  # 环境不满足：输出里已写原因
    if proc.returncode != 0:
        for line in out[-12:]:
            print(f"      {line.strip()}")
        raise SystemExit(proc.returncode)


def main() -> int:
    ap = argparse.ArgumentParser(description="编译 → 测试 → 契约校验 → 设置弹窗 → 一条龙发现")
    ap.add_argument("--no-validate", action="store_true", help="跳过契约校验")
    ap.add_argument("--min-tests", type=int, default=MIN_TESTS)
    ap.add_argument("--qt-python", default=QT_PYTHON_DEFAULT, help="带 PySide6 的解释器")
    args = ap.parse_args()

    step_compile()
    step_tests(args.min_tests)
    if not args.no_validate:
        step_validate()
    step_settings_page(args.qt_python)
    step_discovery(args.qt_python)
    print("GATE PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
