from __future__ import annotations

import importlib.util
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

_SCRIPT_PATH = (
    Path(__file__).resolve().parents[2] / "scripts" / "render_keepalive_daemon.py"
)
_SPEC = importlib.util.spec_from_file_location("render_keepalive_daemon", _SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
daemon = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(daemon)


def test_keepalive_daemon_pings_health_and_triggers_cleanup() -> None:
    seen: list[tuple[str, str, str | None]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            seen.append(("GET", self.path, self.headers.get("Authorization")))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}')

        def do_POST(self) -> None:  # noqa: N802
            seen.append(("POST", self.path, self.headers.get("Authorization")))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"cleaned_count":0}')

        def log_message(self, format: str, *args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        rc = daemon.run_loop(
            health_url=f"http://127.0.0.1:{port}/api/health",
            cleanup_url=f"http://127.0.0.1:{port}/internal/cleanup",
            cron_secret="test-cron-secret",
            once=True,
        )
        assert rc == 0
        assert ("GET", "/api/health", None) in seen
        assert ("POST", "/internal/cleanup", "Bearer test-cron-secret") in seen
    finally:
        server.shutdown()
        server.server_close()


def test_keepalive_daemon_returns_nonzero_when_unreachable() -> None:
    rc = daemon.run_loop(
        health_url="http://127.0.0.1:9/api/health",
        timeout=0.5,
        once=True,
    )
    assert rc == 1
