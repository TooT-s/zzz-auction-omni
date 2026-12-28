"""Structured JSONL event journal + diagnostic bundle export."""
from __future__ import annotations

import json
import platform
import sys
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Optional


class Journal:
    def __init__(self, log_dir: Optional[Path] = None, persist: bool = False, memory_limit: int = 3000) -> None:
        self.log_dir = Path(log_dir) if log_dir else None
        self.persist = bool(persist and self.log_dir is not None)
        self.events: deque[dict[str, Any]] = deque(maxlen=memory_limit)
        self._seq = 0
        if self.persist:
            self.log_dir.mkdir(parents=True, exist_ok=True)

    def event(self, event_kind: str, **payload: Any) -> dict[str, Any]:
        self._seq += 1
        ev = {"seq": self._seq, "ts": round(time.time(), 3), **payload, "kind": event_kind}
        self.events.append(ev)
        if self.persist:
            try:
                with (self.log_dir / "events.jsonl").open("a", encoding="utf-8") as f:
                    f.write(json.dumps(ev, ensure_ascii=False, default=str) + "\n")
            except OSError:
                pass
        return ev

    def recent(self, n: int = 100, kinds: Optional[set[str]] = None) -> list[dict[str, Any]]:
        evs = list(self.events)
        if kinds:
            evs = [e for e in evs if e.get("kind") in kinds]
        return evs[-n:]

    def export_diagnostics(self, path: Optional[Path] = None, **extra: Any) -> Path:
        """Write a self-contained diagnostic JSON (no screenshots, no credentials)."""
        base = self.log_dir or Path.cwd() / "var"
        base.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        out = Path(path) if path else base / f"diag-{stamp}.json"
        bundle = {
            "schema": 1,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "event_count": len(self.events),
            "events": list(self.events)[-800:],
            "extra": extra,
        }
        out.write_text(json.dumps(bundle, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        return out

    def clear(self) -> None:
        self.events.clear()
