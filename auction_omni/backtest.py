"""离线回放：拿历史账本比较策略，而不是凭感觉调参。

数据来自插件自己的两份 JSONL（不需要游戏、不需要联网）：

* ``journal``：每局的阶段流转、点击、异常；
* ``intents``：每次出价的意图（同价只登记一次）。

回放只回答三个问题：每种风格赢过几局、单位时间赚多少、异常率多高。
它不重算估值——估值那部分已经在线上按当时信息算过，回放篡改它就等于自欺。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable


@dataclass
class RoundResult:
    style: str
    matches: int = 0
    wins: int = 0
    net: int = 0
    seconds: float = 0.0
    anomalies: int = 0

    @property
    def win_rate(self) -> float:
        return self.wins / self.matches if self.matches else 0.0

    @property
    def net_per_minute(self) -> float:
        return self.net / (self.seconds / 60.0) if self.seconds > 0 else 0.0

    def as_payload(self) -> dict[str, Any]:
        return {"style": self.style, "matches": self.matches, "wins": self.wins,
                "win_rate": round(self.win_rate, 3), "net": self.net,
                "net_per_minute": round(self.net_per_minute, 1),
                "seconds": round(self.seconds, 1), "anomalies": self.anomalies}


def _iter_jsonl(path: Path) -> Iterable[dict[str, Any]]:
    if not path.exists():
        return
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                yield row


def replay(journal_path: Path | str, *, intents_path: Path | str | None = None) -> dict[str, RoundResult]:
    """按 ``style`` 分桶统计。风格取自 journal 里的 settlement 记录。"""
    buckets: dict[str, RoundResult] = {}
    spans: dict[str, list[float]] = {}

    for row in _iter_jsonl(Path(journal_path)):
        kind = str(row.get("kind") or "")
        style = str(row.get("style") or "unknown")
        bucket = buckets.setdefault(style, RoundResult(style=style))
        if kind == "settlement":
            bucket.matches += 1
            bucket.net += int(row.get("net") or 0)
            if row.get("won") is True:
                bucket.wins += 1
            if row.get("seconds") is not None:
                bucket.seconds += float(row.get("seconds") or 0.0)
        elif kind in ("anomaly", "recovery_stop", "balance_mismatch"):
            bucket.anomalies += 1

    if intents_path:
        # 意图侧只用来补"没结算但点了很多次"的证据：不计入收益，只计异常率
        for row in _iter_jsonl(Path(intents_path)):
            if str(row.get("kind") or "") == "abort":
                style = str(row.get("style") or "unknown")
                buckets.setdefault(style, RoundResult(style=style)).anomalies += 1
    return buckets


def rank(buckets: dict[str, RoundResult]) -> list[RoundResult]:
    """按单位时间收益排序；样本不足 1 局的排后面（避免 1 局爆赚登顶）。"""
    def key(item: RoundResult) -> tuple[int, float]:
        return (1 if item.matches >= 1 else 0, item.net_per_minute)
    return sorted(buckets.values(), key=key, reverse=True)


def report(buckets: dict[str, RoundResult]) -> str:
    if not buckets:
        return "回放：没有可用的结算记录"
    lines = ["回放对比（按单位时间收益排序）"]
    for index, item in enumerate(rank(buckets), start=1):
        lines.append(
            f"{index}. {item.style:<10} 局数 {item.matches:>3} 胜率 {item.win_rate:.2f} "
            f"净收 {item.net:>10,} 分钟收益 {item.net_per_minute:>10.1f} 异常 {item.anomalies}"
        )
    return "\n".join(lines)
