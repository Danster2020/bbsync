# /// script
# requires-python = ">=3.10"
# dependencies = ["playwright>=1.45", "requests>=2.31"]
# ///
"""
Local web UI for bbsync.  Run:  uv run bbsync_web.py   → opens http://127.0.0.1:8765
Only listens on 127.0.0.1, so nothing is reachable from other machines.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "bbsync.py"
CONFIG_PATH = Path.home() / ".bbsync" / "config.json"
PORT = 8765

DEFAULTS = {
    "url": "",
    "out": str(Path.home() / "Blackboard"),
    "ext": "",
    "selected": [],          # courseIds; empty = all courses
    "courses": [],           # last fetched list
    "autosync_hours": 0,     # 0 = off
    "last_sync": None,
}


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text()))
        except json.JSONDecodeError:
            pass
    return cfg


def save_config(cfg: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=1))


class Job:
    """Runs one bbsync process at a time and collects its output."""

    def __init__(self):
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.action = None
        self.lines: list[str] = []
        self.exit_code: int | None = None
        self.seq = 0  # increments per job so the UI can tell runs apart

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, action: str, cfg: dict) -> str | None:
        with self.lock:
            if self.running:
                return "A job is already running."
            if not cfg.get("url"):
                return "Set your Blackboard URL first."
            args = [sys.executable, "-u", str(SCRIPT), "--url", cfg["url"], "--out", cfg["out"]]
            if action == "login":
                args += ["--login", "--list", "--json"]
            elif action == "list":
                args += ["--list", "--json"]
            elif action in ("sync", "dry"):
                for cid in cfg.get("selected") or []:
                    args += ["--course", cid]
                if cfg.get("ext"):
                    args += ["--ext", cfg["ext"]]
                if action == "dry":
                    args.append("--dry-run")
            else:
                return f"Unknown action {action}"
            self.action, self.lines, self.exit_code = action, [], None
            self.seq += 1
            self.proc = subprocess.Popen(
                args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=1,
                text=True, encoding="utf-8", errors="replace",
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            )
            threading.Thread(target=self._pump, args=(self.proc, action), daemon=True).start()
            return None

    def _pump(self, proc: subprocess.Popen, action: str) -> None:
        assert proc.stdout
        for line in proc.stdout:
            line = line.rstrip("\n")
            if line.startswith("@@COURSES "):
                cfg = load_config()
                cfg["courses"] = json.loads(line[len("@@COURSES "):])
                save_config(cfg)
                continue
            self.lines.append(line)
        self.exit_code = proc.wait()
        if action == "sync" and self.exit_code == 0:
            cfg = load_config()
            cfg["last_sync"] = time.time()
            save_config(cfg)

    def stop(self) -> None:
        if self.running:
            self.proc.terminate()

    def status(self, since: int) -> dict:
        return {
            "running": self.running,
            "action": self.action,
            "seq": self.seq,
            "exit_code": self.exit_code,
            "lines": self.lines[since:],
            "total": len(self.lines),
        }


JOB = Job()


def autosync_loop() -> None:
    while True:
        time.sleep(60)
        cfg = load_config()
        hours = float(cfg.get("autosync_hours") or 0)
        if hours <= 0 or JOB.running or not cfg.get("url"):
            continue
        if time.time() - (cfg.get("last_sync") or 0) >= hours * 3600:
            JOB.start("sync", cfg)


def open_folder(path: Path) -> None:
    """Show a folder in Finder / Explorer / the Linux file manager."""
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # keep the terminal quiet
        pass

    def _send(self, code: int, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def _same_origin(self) -> bool:
        # block other websites from driving this local server
        origin = self.headers.get("Origin")
        return origin is None or origin in (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}")

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            return self._send(200, (HERE / "web" / "index.html").read_bytes(), "text/html; charset=utf-8")
        if self.path == "/api/config":
            return self._send(200, load_config())
        if self.path.startswith("/api/status"):
            since = int(self.path.partition("since=")[2] or 0)
            return self._send(200, JOB.status(since))
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._same_origin():
            return self._send(403, {"error": "forbidden"})
        body = self._body()
        if self.path == "/api/config":
            cfg = load_config()
            for k in ("url", "out", "ext", "selected", "autosync_hours"):
                if k in body:
                    cfg[k] = body[k]
            save_config(cfg)
            return self._send(200, cfg)
        if self.path == "/api/run":
            err = JOB.start(body.get("action", ""), load_config())
            return self._send(409 if err else 200, {"error": err} if err else {"ok": True})
        if self.path == "/api/stop":
            JOB.stop()
            return self._send(200, {"ok": True})
        if self.path == "/api/open":
            out = Path(load_config()["out"]).expanduser()
            out.mkdir(parents=True, exist_ok=True)
            open_folder(out)
            return self._send(200, {"ok": True})
        self._send(404, {"error": "not found"})


def main():
    threading.Thread(target=autosync_loop, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    url = f"http://127.0.0.1:{PORT}"
    print(f"bbsync UI running at {url}  (Ctrl+C to quit)")
    if "--no-browser" not in sys.argv:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        JOB.stop()


if __name__ == "__main__":
    main()
