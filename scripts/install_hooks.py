#!/usr/bin/env python3
"""把 `scripts/gate.py` 装成 git pre-commit 钩子。

为什么用脚本而不是直接手写 `.git/hooks/pre-commit`：钩子不进版本库，
换机器/重新 clone 就没了；这个脚本可以重复执行（幂等），也把"钩子调用谁、
怎么找解释器"写进仓库，便于审计。

钩子只做两件事：调 `gate.py`、把退出码原样透传。它不解析输出、不吞错误——
`gate.py` 已经自己做过正/反向对照，钩子再加一层判断只会让两处判据打架。
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / ".git" / "hooks" / "pre-commit"

BODY = """#!/bin/sh
# 由 scripts/install_hooks.py 生成，请勿手改（改那个脚本再重装）。
set -e
cd "$(git rev-parse --show-toplevel)"

# 优先用**安装钩子时的那个解释器**（{interpreter}）：PATH 上第一个 python3 未必装了 pytest，
# 实测本机 python3 就没有，于是钩子会以"0 条通过"误报成测试失败。
PY="{interpreter}"
if [ ! -x "$PY" ]; then
    for cand in python python3; do
        if command -v "$cand" >/dev/null 2>&1 && "$cand" -c "import pytest" >/dev/null 2>&1; then
            PY="$cand"; break
        fi
    done
fi
if [ -z "$PY" ]; then
    echo "[gate] 找不到 python 解释器，拒绝提交（宁可不提交，也不要静默跳过闸门）" >&2
    exit 1
fi

echo "[gate] $PY scripts/gate.py"
exec "$PY" scripts/gate.py
"""


def main() -> int:
    if not (ROOT / ".git").exists():
        print(f"找不到 .git：{ROOT}", file=sys.stderr)
        return 2
    HOOK.parent.mkdir(parents=True, exist_ok=True)
    body = BODY.replace("{interpreter}", sys.executable.replace("\\", "/"))
    HOOK.write_text(body, encoding="utf-8", newline="\n")
    mode = HOOK.stat().st_mode
    HOOK.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    print(f"已安装：{HOOK}")
    print("验证：sh .git/hooks/pre-commit   # 期望 exit=0 且最后一行是 GATE PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
