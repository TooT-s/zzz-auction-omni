"""外部算子的客户端：一次请求一行 JSON，超时/崩溃/找不到解释器一律返回 None。

三条硬约束（都是被上游那个 13 KB 客户端趟出来的）：

1. **绝不阻塞出价**：``timeout`` 默认 2.5s，超时就杀掉重起一次，仍失败则本次不带引擎。
2. **绝不污染解释器**：默认用**当前进程的解释器**跑 ``-m auction_omni.engine_worker``，
   不探测、不安装、不改一条龙的 venv；想换 Rust 算子就把 ``engine_command`` 指过去。
3. **绝不猜结果**：返回 ``None`` 表示"没算"，调用方必须自己降级，不能把 None 当 0。
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from typing import Any

REQUEST_TIMEOUT = 2.5
_RESTART_BUDGET = 1


class EngineClient:
    """单一常驻 worker 的同步客户端（加锁，可多线程调用）。"""

    def __init__(self, command: str | None = None, *, timeout: float = REQUEST_TIMEOUT,
                 cwd: str | None = None) -> None:
        self._command = command
        self._timeout = timeout
        self._cwd = cwd
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._lines: "queue.Queue[str | None]" = queue.Queue()
        self._seq = 0
        self._broken = False
        self._stderr: list[str] = []

    # ---------------------------------------------------------------- 生命周期
    def _argv(self) -> list[str]:
        if self._command:
            return [self._command]
        return [sys.executable, "-m", "auction_omni.engine_worker"]

    def _env(self) -> dict:
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"
        if not self._command:
            pkg_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            env["PYTHONPATH"] = os.pathsep.join(
                [pkg_parent] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])
            )
        return env

    def _reader(self, proc: subprocess.Popen) -> None:
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                self._lines.put(line)
        except Exception:  # noqa: BLE001
            pass
        finally:
            self._lines.put(None)

    def _reader_err(self, proc: subprocess.Popen) -> None:
        try:
            if proc.stderr is None:
                return
            for line in proc.stderr:
                self._stderr.append(line.strip()[:300])
                del self._stderr[:-20]
        except Exception:  # noqa: BLE001
            pass

    def start(self) -> bool:
        with self._lock:
            return self._start_locked()

    def _start_locked(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        if self._broken:
            return False
        try:
            proc = subprocess.Popen(
                self._argv(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                env=self._env(), cwd=self._cwd,
                creationflags=0x08000000 if os.name == "nt" else 0,
            )
        except Exception:  # noqa: BLE001
            self._broken = True
            return False
        self._proc = proc
        self._lines = queue.Queue()
        threading.Thread(target=self._reader, args=(proc,), daemon=True).start()
        threading.Thread(target=self._reader_err, args=(proc,), daemon=True).start()
        return True

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()

    def _stop_locked(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
            proc.wait(timeout=1.5)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass

    # ---------------------------------------------------------------- 请求
    def _send(self, op: str, payload: dict) -> dict | None:
        if self._proc is None and not self._start_locked():
            return None
        assert self._proc is not None
        self._seq += 1
        rid = self._seq
        line = json.dumps({"id": rid, "op": op, "payload": payload}, ensure_ascii=False)
        try:
            assert self._proc.stdin is not None
            self._proc.stdin.write(line + "\n")
            self._proc.stdin.flush()
        except Exception:  # noqa: BLE001
            self._stop_locked()
            return None
        deadline = self._timeout
        while True:
            try:
                raw = self._lines.get(timeout=deadline)
            except queue.Empty:
                self._stop_locked()
                return None
            if raw is None:
                self._stop_locked()
                return None
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            if data.get("id") != rid:
                continue
            if not data.get("ok"):
                return {"__error__": str(data.get("error") or "")}
            return data.get("result")

    def request(self, op: str, payload: dict) -> dict | None:
        """对外唯一入口；失败返回 None，绝不抛。"""
        for attempt in range(_RESTART_BUDGET + 1):
            with self._lock:
                res = self._send(op, payload)
            if res is not None and "__error__" not in res:
                return res
            if res is not None and "__error__" in res:
                # 引擎说"我不会"或"算炸了"：不重试，直接降级
                return None
            if attempt >= _RESTART_BUDGET:
                self._broken = True
                return None
        return None

    def available(self) -> bool:
        return self.request("ping", {}) is not None

    @property
    def last_error(self) -> list[str]:
        return list(self._stderr)
