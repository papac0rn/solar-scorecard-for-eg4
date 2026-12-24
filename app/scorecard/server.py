"""The local report server: 127.0.0.1 only. Serves the page and the day reports, and exits after 2 hours without a
request (the page pings every minute while it is open)."""
from __future__ import annotations

import json
import re
import socket
import subprocess
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import VERSION
from .common import DASH, HOME, PORTS, PYTHONW, ROOT, fingerprint

APP_ID = "solar-scorecard-for-eg4"
INSTANCE = fingerprint(str(HOME), VERSION)             # this install at this version
IDLE_EXIT_S = 2 * 3600
_last_hit = time.monotonic()


class Handler(BaseHTTPRequestHandler):
    server_version = "SolarScorecard"

    def log_message(self, *_args):  # quiet
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj).encode("utf-8"), "application/json")

    def do_GET(self):  # noqa: N802
        global _last_hit
        _last_hit = time.monotonic()
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            return self._send(403, b"forbidden", "text/plain")
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            return self._file(DASH / "index.html", "text/html; charset=utf-8")
        if path == "/data.json":
            return self._file(DASH / "data.json", "application/json")
        if path == "/api/ping":
            return self._json({"ok": True, "app": APP_ID, "instance": INSTANCE})
        m = re.fullmatch(r"/api/day/(\d{4}-\d{2}-\d{2})", path)
        if m:
            from . import dayview
            try:
                return self._json(dayview.day_report(date.fromisoformat(m.group(1))))
            except Exception as err:  # noqa: BLE001
                return self._json({"ok": False, "error": f"{type(err).__name__}: {err}"[:200]}, 500)
        return self._send(404, b"not found", "text/plain")

    def _file(self, p: Path, ctype: str) -> None:
        try:
            self._send(200, p.read_bytes(), ctype)
        except OSError:
            self._send(404, b"not built yet", "text/plain")


def _idle_watch(httpd: ThreadingHTTPServer) -> None:
    while True:
        time.sleep(60)
        if time.monotonic() - _last_hit > IDLE_EXIT_S:
            httpd.shutdown()
            return


def serve(port: int | None = None) -> int:
    httpd = ThreadingHTTPServer(("127.0.0.1", port or PORTS[0]), Handler)
    threading.Thread(target=_idle_watch, args=(httpd,), daemon=True).start()
    httpd.serve_forever()
    return 0


def _probe(port: int) -> str:
    """'mine', 'free' or 'other' (another program, or an older version of this one that will time out by itself)."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=1.5) as r:
            return "mine" if json.loads(r.read().decode("utf-8")).get("instance") == INSTANCE else "other"
    except (ValueError, AttributeError):
        return "other"
    except OSError:
        with socket.socket() as sk:
            sk.settimeout(0.5)
            return "other" if sk.connect_ex(("127.0.0.1", port)) == 0 else "free"


def ensure_running() -> str:
    with ThreadPoolExecutor(len(PORTS)) as pool:      # a closed port takes Windows a second or two to report
        states = dict(zip(PORTS, pool.map(_probe, PORTS)))
    port = next((p for p, st in states.items() if st == "mine"), None)
    if port is None:
        port = next((p for p, st in states.items() if st == "free"), None)
        if port is None:
            raise RuntimeError("no free local port")
        flags = 0x00000008 | 0x08000000  # DETACHED_PROCESS | CREATE_NO_WINDOW
        subprocess.Popen([str(PYTHONW), "-I", str(ROOT / "main.py"), "serve", str(port)], cwd=str(ROOT),
                         creationflags=flags, close_fds=True)
        for _ in range(40):
            time.sleep(0.25)
            if _probe(port) == "mine":
                break
        else:
            raise RuntimeError("the local server did not start")
    return f"http://127.0.0.1:{port}/"
