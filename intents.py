"""执行意图账本：写前幂等 + 两阶段余额对账 + 崩溃恢复。

为什么需要它：OCR 会重复出同样的画面，状态机可能在同一回合里第二次看到
「下一合法出价 = 400,000」，如果照直再点一次，就是一次真实的重复出价。
所有会花钱的动作都必须先在这里登记，签名相同即视为已发生过。

签名 = sha256(kind|match|round|phase|amount|price_seen) 的前 16 位；
不含时间戳，所以「同一回合同一价格」天然只会被放行一次。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

PENDING = "pending"
CONFIRMED = "confirmed"
ABORTED = "aborted"
ORPHAN = "orphan"


def intent_signature(kind: str, match_id: str, round_num: int, phase: str, amount: int, price_seen: int) -> str:
    raw = f"{kind}|{match_id}|{int(round_num)}|{phase}|{int(amount)}|{int(price_seen)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


@dataclass
class IntentRecord:
    intent_id: str
    kind: str
    match_id: str
    round_num: int
    phase: str
    amount: int
    price_seen: int
    state: str = PENDING
    ts: float = field(default_factory=time.time)
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "intent_id": self.intent_id,
            "kind": self.kind,
            "match_id": self.match_id,
            "round_num": int(self.round_num),
            "phase": self.phase,
            "amount": int(self.amount),
            "price_seen": int(self.price_seen),
            "state": self.state,
            "ts": float(self.ts),
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "IntentRecord":
        return cls(
            intent_id=str(data["intent_id"]),
            kind=str(data["kind"]),
            match_id=str(data["match_id"]),
            round_num=int(data.get("round_num", 0)),
            phase=str(data.get("phase", "")),
            amount=int(data.get("amount", 0)),
            price_seen=int(data.get("price_seen", 0)),
            state=str(data.get("state", PENDING)),
            ts=float(data.get("ts", 0.0)),
            note=str(data.get("note", "")),
        )


class IntentLedger:
    """追加写入的 JSONL 意图账本；进程重启后状态可恢复。"""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._records: dict[str, IntentRecord] = {}
        self._load()

    # ------------------------------------------------------------------ io
    def _load(self) -> None:
        if not self.path.exists():
            return
        with self.path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = IntentRecord.from_dict(json.loads(line))
                except (ValueError, KeyError, TypeError):
                    continue
                self._records[record.intent_id] = record

    def _append(self, record: IntentRecord) -> None:
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record.to_dict(), ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    # -------------------------------------------------------------- queries
    def get(self, intent_id: str) -> Optional[IntentRecord]:
        return self._records.get(intent_id)

    def has(self, intent_id: str) -> bool:
        return intent_id in self._records

    def is_effective(self, intent_id: str) -> bool:
        """已确认或已登记但未收敛的意图都不可重复执行。"""
        record = self._records.get(intent_id)
        return record is not None and record.state in (PENDING, CONFIRMED, ORPHAN)

    def pending(self) -> list[IntentRecord]:
        return [r for r in self._records.values() if r.state == PENDING]

    def confirmed_spend(self, match_id: str) -> int:
        return sum(r.amount for r in self._records.values() if r.state == CONFIRMED and r.match_id == match_id)

    def net_of(self) -> int:
        """账本口径的净流水（负数为花钱）；仅用于看板展示，不参与决策。"""
        return -sum(r.amount for r in self._records.values() if r.state == CONFIRMED)

    def summary(self, limit: int = 20) -> dict[str, Any]:
        states: dict[str, int] = {}
        for record in self._records.values():
            states[record.state] = states.get(record.state, 0) + 1
        recent = sorted(self._records.values(), key=lambda r: r.ts, reverse=True)[:limit]
        return {
            "total": len(self._records),
            "states": states,
            "pending": len(self.pending()),
            "recent": [r.to_dict() for r in recent],
        }

    # ----------------------------------------------------------- mutations
    def begin(self, kind: str, match_id: str, round_num: int, phase: str, amount: int, price_seen: int,
              note: str = "") -> tuple[bool, IntentRecord]:
        """登记一个待执行意图。返回 (是否允许执行, 记录)。签名已存在时不允许。"""
        intent_id = intent_signature(kind, match_id, round_num, phase, amount, price_seen)
        existing = self._records.get(intent_id)
        if existing is not None and self.is_effective(intent_id):
            return False, existing
        record = IntentRecord(
            intent_id=intent_id,
            kind=kind,
            match_id=match_id,
            round_num=int(round_num),
            phase=phase,
            amount=int(amount),
            price_seen=int(price_seen),
            state=PENDING,
            note=note,
        )
        self._records[intent_id] = record
        self._append(record)
        return True, record

    def confirm(self, intent_id: str, note: str = "") -> Optional[IntentRecord]:
        return self._transition(intent_id, CONFIRMED, note)

    def abort(self, intent_id: str, note: str = "") -> Optional[IntentRecord]:
        return self._transition(intent_id, ABORTED, note)

    def _transition(self, intent_id: str, state: str, note: str = "") -> Optional[IntentRecord]:
        record = self._records.get(intent_id)
        if record is None:
            return None
        record.state = state
        if note:
            record.note = note
        self._append(record)
        return record

    # ------------------------------------------------------------ recovery
    def recover(self) -> list[IntentRecord]:
        """崩溃恢复：上次进程留下的 pending 一律降级为 orphan（禁止重放，等待对账）。"""
        orphans: list[IntentRecord] = []
        for record in self.pending():
            record.state = ORPHAN
            record.note = (record.note + " | 进程中断，待余额对账").strip(" |")
            self._append(record)
            orphans.append(record)
        return orphans

    def settle_orphans(self, observed_spend: int) -> dict[str, Any]:
        """用一次对账结果收敛 orphan：观察到的花费 >= 已登记额则视为已执行。"""
        orphans = [r for r in self._records.values() if r.state == ORPHAN]
        if not orphans:
            return {"resolved": 0, "remaining": 0}
        budget = max(0, int(observed_spend))
        resolved = 0
        for record in sorted(orphans, key=lambda r: r.ts):
            if record.amount <= budget:
                budget -= record.amount
                record.state = CONFIRMED
                record.note = (record.note + " | 对账确认").strip(" |")
                resolved += 1
            else:
                record.state = ABORTED
                record.note = (record.note + " | 对账判定未执行").strip(" |")
            self._append(record)
        remaining = len([r for r in self._records.values() if r.state == ORPHAN])
        return {"resolved": resolved, "remaining": remaining}


def reconcile_balance(balance_before: int, balance_after: int, expected_spend: int) -> dict[str, Any]:
    """两阶段余额对账：屏幕余额差应当等于本回合已确认花费。"""
    delta = int(balance_before) - int(balance_after)
    expected = int(expected_spend)
    if delta < 0:
        verdict = "income"
    elif delta == expected:
        verdict = "matched"
    elif delta > expected:
        verdict = "unexpected_spend"
    else:
        verdict = "under_spend"
    return {"delta": delta, "expected": expected, "verdict": verdict}


def dump_records(records: Iterable[IntentRecord]) -> list[dict[str, Any]]:
    return [r.to_dict() for r in records]
