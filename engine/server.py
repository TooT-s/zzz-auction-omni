"""Local HTTP console (stdlib only): dashboard API + single-page app.

Default: http://127.0.0.1:8770  (port 8765 is deliberately avoided because
existing predictors in the wild bind it).
"""
from __future__ import annotations

import json
import threading
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

from .config import OmniConfig
from .simulator import VAR_DIR, make_demo_run, run_simulation

ROOT = Path(__file__).resolve().parent.parent
PKG_DIR = Path(__file__).resolve().parent
WEB_DIR = PKG_DIR / "web"
REPORT_PATH = PKG_DIR / "data" / "report.json"


class AppState:
    def __init__(self, var_dir: Optional[Path] = None, report_path: Optional[Path] = None) -> None:
        self.var_dir = Path(var_dir or VAR_DIR)
        self.var_dir.mkdir(parents=True, exist_ok=True)
        self.report_path = Path(report_path or REPORT_PATH)
        self.lock = threading.Lock()
        self.run: Optional[dict[str, Any]] = self._load_latest()

    def _load_latest(self) -> Optional[dict[str, Any]]:
        p = self.var_dir / "latest_run.json"
        if not p.exists():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return None

    def report(self) -> dict[str, Any]:
        return json.loads(self.report_path.read_text(encoding="utf-8"))

    def latest(self) -> dict[str, Any]:
        return self.run or {}

    def set_run(self, run: dict[str, Any]) -> None:
        self.run = run
        (self.var_dir / "latest_run.json").write_text(
            json.dumps(run, ensure_ascii=False, indent=1, default=str), encoding="utf-8")

    def simulate(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            seed = int(payload.get("seed", 7))
            if payload.get("demo", True):
                run = make_demo_run(seed=seed)
            else:
                cfg = OmniConfig(
                    venue=str(payload.get("venue", "xingui")),
                    strategy=str(payload.get("strategy", "smart")),
                    risk=str(payload.get("risk", "balanced")),
                    agent=str(payload.get("agent", "yeshunguang")),
                    sims=int(payload.get("sims", 2000)),
                    seed=seed,
                ).validate()
                run = run_simulation(
                    cfg, matches=int(payload.get("matches", 24)), seed=seed,
                    fault_rate=float(payload.get("fault_rate", 0.0)), persist=False,
                    include_matrix=bool(payload.get("matrix", True)),
                    run_label="console-run",
                )
            self.set_run(run)
            return run


def _json_bytes(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")


def make_handler(state: AppState):
    class Handler(BaseHTTPRequestHandler):
        server_version = "AuctionOmni/0.1"

        def log_message(self, fmt: str, *args: Any) -> None:  # quiet
            pass

        def _send(self, code: int, body: bytes, ctype: str, extra: Optional[dict[str, str]] = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _json(self, obj: Any, code: int = 200) -> None:
            self._send(code, _json_bytes(obj), "application/json; charset=utf-8")

        def do_GET(self) -> None:
            path = urllib.parse.urlparse(self.path).path
            try:
                if path in ("/", "/index.html"):
                    html = (WEB_DIR / "index.html").read_bytes()
                    self._send(200, html, "text/html; charset=utf-8")
                elif path == "/api/health":
                    self._json({"ok": True, "ts": time.time(), "has_run": state.run is not None})
                elif path == "/api/report":
                    self._json(state.report())
                elif path == "/api/run":
                    run = state.latest()
                    if not run:
                        self._json({"error": "no run yet", "hint": "POST /api/simulate or run `python -m omni.cli demo`"}, 404)
                    else:
                        self._json(run)
                elif path.startswith("/assets/"):
                    rel = path[len("/assets/"):].replace("..", "")
                    fp = (WEB_DIR / rel).resolve()
                    if fp.is_file() and WEB_DIR.resolve() in fp.parents:
                        self._send(200, fp.read_bytes(), "application/octet-stream")
                    else:
                        self._json({"error": "not found"}, 404)
                else:
                    self._json({"error": "not found", "path": path}, 404)
            except Exception as exc:
                self._json({"error": str(exc), "trace": traceback.format_exc()[-1200:]}, 500)

        def do_POST(self) -> None:
            path = urllib.parse.urlparse(self.path).path
            try:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(min(length, 1_000_000)) if length else b"{}"
                payload = json.loads(raw.decode("utf-8") or "{}")
                if path == "/api/simulate":
                    if not isinstance(payload, dict):
                        payload = {}
                    run = state.simulate(payload)
                    self._json({
                        "ok": True, "run_id": run.get("run_id"),
                        "summary": run.get("summary"), "calibration": run.get("calibration"),
                        "elapsed_sec": run.get("elapsed_sec"),
                    })
                elif path == "/api/export_diag":
                    from .journal import Journal
                    run = state.latest()
                    j = Journal()
                    out = j.export_diagnostics(state.var_dir / "console_diagnostics.json",
                                              summary=(run or {}).get("summary"),
                                              calibration=(run or {}).get("calibration"))
                    self._json({"ok": True, "path": str(out)})
                else:
                    self._json({"error": "not found", "path": path}, 404)
            except Exception as exc:
                self._json({"error": str(exc), "trace": traceback.format_exc()[-1200:]}, 500)

    return Handler


def make_server(host: str = "127.0.0.1", port: int = 8770,
                var_dir: Optional[Path] = None) -> ThreadingHTTPServer:
    state = AppState(var_dir=var_dir)
    server = ThreadingHTTPServer((host, port), make_handler(state))
    server.daemon_threads = True
    return server


def serve(host: str = "127.0.0.1", port: int = 8770) -> None:
    server = make_server(host, port)
    print(f"[omni] console: http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    serve()
