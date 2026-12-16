#!/usr/bin/env python3
"""Lightweight keep-alive daemon for Render-hosted NetLab backend.

Prevents Render Free Web Service 15-minute idle spin-down by sending periodic
lightweight GET requests to `/api/health` (and optional hourly `/internal/cleanup`).
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

DEFAULT_HEALTH_URL = "https://pmn-netlab-backend.onrender.com/api/health"
DEFAULT_INTERVAL_SECONDS = 300
MIN_INTERVAL_SECONDS = 30


class KeepAliveStop(Exception):
    """Signal interruption sentinel."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ping_health(url: str, timeout: float = 15.0) -> tuple[int, float]:
    """Send a single GET request to the backend health endpoint."""
    started = time.monotonic()
    req = urllib.request.Request(
        url,
        method="GET",
        headers={"User-Agent": "netlab-keepalive-daemon/1.0"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        resp.read(256)
        elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
        return resp.status, elapsed_ms


def trigger_cleanup(url: str, cron_secret: str, timeout: float = 20.0) -> int:
    """Send an authenticated POST request to /internal/cleanup."""
    req = urllib.request.Request(
        url,
        data=b"{}",
        method="POST",
        headers={
            "Authorization": f"Bearer {cron_secret}",
            "Content-Type": "application/json",
            "User-Agent": "netlab-keepalive-daemon/1.0",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        resp.read(512)
        return resp.status


def run_loop(
    health_url: str,
    interval_seconds: int = DEFAULT_INTERVAL_SECONDS,
    cleanup_url: str | None = None,
    cron_secret: str | None = None,
    cleanup_interval_seconds: int = 3600,
    timeout: float = 15.0,
    once: bool = False,
) -> int:
    """Run keep-alive pings continuously until interrupted (or once if --once)."""
    stop_requested = False

    def _handle_signal(_signum: int, _frame: object) -> None:
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    last_cleanup: float | None = None
    interval = max(MIN_INTERVAL_SECONDS, int(interval_seconds))
    exit_code = 0

    while not stop_requested:
        try:
            code, ms = ping_health(health_url, timeout=timeout)
            print(f"[{_utc_now()}] OK GET {health_url} -> {code} ({ms}ms)", flush=True)
            exit_code = 0
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            print(f"[{_utc_now()}] WARN GET {health_url} failed: {exc}", file=sys.stderr, flush=True)
            exit_code = 1

        now = time.monotonic()
        if cleanup_url and cron_secret and (
            last_cleanup is None or (now - last_cleanup) >= cleanup_interval_seconds
        ):
            try:
                c_code = trigger_cleanup(cleanup_url, cron_secret, timeout=timeout)
                print(f"[{_utc_now()}] OK POST {cleanup_url} -> {c_code}", flush=True)
                last_cleanup = now
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                print(f"[{_utc_now()}] WARN POST {cleanup_url} failed: {exc}", file=sys.stderr, flush=True)

        if once or stop_requested:
            break

        slept = 0
        while slept < interval and not stop_requested:
            step = min(1, interval - slept)
            time.sleep(step)
            slept += step

    return exit_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Keep Render NetLab backend warm.")
    parser.add_argument(
        "--url",
        default=os.environ.get("NETLAB_KEEPALIVE_URL", DEFAULT_HEALTH_URL),
        help="Health check URL to ping periodically.",
    )
    parser.add_argument(
        "--cleanup-url",
        default=os.environ.get("NETLAB_CLEANUP_URL", ""),
        help="Optional /internal/cleanup URL to invoke hourly when NETLAB_CRON_SECRET is set.",
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=int(os.environ.get("NETLAB_KEEPALIVE_INTERVAL", DEFAULT_INTERVAL_SECONDS)),
        help="Seconds between keep-alive pings (default: 300, min: 30).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=15.0,
        help="HTTP timeout in seconds.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Send one ping and exit immediately.",
    )
    args = parser.parse_args(argv)
    return run_loop(
        health_url=args.url,
        interval_seconds=args.interval,
        cleanup_url=args.cleanup_url.strip() or None,
        cron_secret=(os.environ.get("NETLAB_CRON_SECRET") or "").strip() or None,
        timeout=args.timeout,
        once=args.once,
    )


if __name__ == "__main__":
    raise SystemExit(main())
