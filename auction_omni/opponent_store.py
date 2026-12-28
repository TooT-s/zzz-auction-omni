"""对手观测的落盘与回放（M3「对手模型在线更新」的持久化）。

问题：``decision.OpponentBook`` 只活在进程里，换一局就忘；跨会话更不用说。
后果不是"少一点经验"，而是每次开挂机都从同一个先验出发——连续挂 8 小时和
刚启动的第一次，胜率估计完全一样，这本身就是一条会被误读成"策略无效"的假象。

设计约束：

* 追加式 JSONL，写失败**不抛异常**（挂机不能因为一条日志写不进去而崩）；
* 读回时跳过坏行（半行 JSON 是进程被杀的常态），并统计跳过数；
* ``replay`` 只做 ``book.observe``，不重算任何东西——重算逻辑留在 ``decision.py``；
* ``trim`` 用临时文件 + ``os.replace`` 原子替换，避免截断到一半时进程退出。
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = ["Observation", "OpponentStore"]


@dataclass(frozen=True)
class Observation:
    """一条对手观测：同一局里"对手最高出价 ÷ 我对箱值的估计"。"""

    ts: str
    arena: str
    remaining: int
    rival_top: int
    ref_value: float
    match_id: str = ""

    def as_line(self) -> dict[str, Any]:
        return {
            "ts": self.ts,
            "arena": self.arena,
            "match": self.match_id,
            "remaining": int(self.remaining),
            "rival_top": int(self.rival_top),
            "ref": round(float(self.ref_value), 3),
        }

    @staticmethod
    def from_line(raw: dict[str, Any]) -> "Observation | None":
        try:
            rival_top = int(raw["rival_top"])
            ref_value = float(raw["ref"])
        except (KeyError, TypeError, ValueError):
            return None
        if rival_top <= 0 or ref_value <= 0:
            return None
        return Observation(
            ts=str(raw.get("ts") or ""),
            arena=str(raw.get("arena") or ""),
            remaining=int(raw.get("remaining") or 0),
            rival_top=rival_top,
            ref_value=ref_value,
            match_id=str(raw.get("match") or ""),
        )


class OpponentStore:
    """``data/opponents.jsonl`` 的薄封装。"""

    def __init__(self, path: str | Path, max_lines: int = 5000) -> None:
        self.path = Path(path)
        self.max_lines = max(1, int(max_lines))

    # ------------------------------------------------------------------ 写
    def append(self, obs: Observation) -> bool:
        """追加一条；成功返回 True。任何 I/O 失败都吞掉并返回 False。"""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            line = json.dumps(obs.as_line(), ensure_ascii=False)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
            return True
        except OSError:
            return False

    # ------------------------------------------------------------------ 读
    def load(self, limit: int | None = None) -> list[Observation]:
        """读回观测；坏行跳过。``limit`` 取**最后** N 条（最近的更有用）。"""
        try:
            text = self.path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
        out: list[Observation] = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                raw = json.loads(line)
            except ValueError:
                continue
            if not isinstance(raw, dict):
                continue
            obs = Observation.from_line(raw)
            if obs is not None:
                out.append(obs)
        if limit is not None and limit >= 0:
            return out[-limit:] if limit else []
        return out

    def replay(self, book: Any, limit: int | None = None) -> int:
        """把观测灌回 ``book``，返回灌入条数。``book`` 只需有 ``observe``。"""
        count = 0
        for obs in self.load(limit=limit):
            try:
                book.observe(obs.rival_top, obs.ref_value, obs.remaining)
            except Exception:  # pragma: no cover - 上游签名变化时不要炸挂机
                continue
            count += 1
        return count

    # ------------------------------------------------------------------ 维护
    def trim(self) -> int:
        """只保留最后 ``max_lines`` 条，返回剩余条数（文件不存在时返回 0）。"""
        rows = self.load()
        if not rows:
            return 0
        keep = rows[-self.max_lines:]
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=".opponents-", dir=str(self.path.parent))
            os.close(fd)
            tmp = Path(tmp_name)
            try:
                with tmp.open("w", encoding="utf-8") as fh:
                    for obs in keep:
                        fh.write(json.dumps(obs.as_line(), ensure_ascii=False) + "\n")
                os.replace(tmp, self.path)
            finally:
                if tmp.exists():
                    tmp.unlink(missing_ok=True)
        except OSError:
            return len(rows)
        return len(keep)
