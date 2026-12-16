from __future__ import annotations

import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Iterator, Optional


@dataclass
class RequestTiming:
    db_ms: float = 0.0
    engine_ms: float = 0.0


_current_timing: ContextVar[Optional[RequestTiming]] = ContextVar(
    "netlab_request_timing", default=None
)


def start_request_timing() -> RequestTiming:
    """Bind a fresh RequestTiming collector to the current async context."""
    timing = RequestTiming()
    _current_timing.set(timing)
    return timing


def get_request_timing() -> Optional[RequestTiming]:
    return _current_timing.get()


def add_db_ms(ms: float) -> None:
    timing = _current_timing.get()
    if timing is not None:
        timing.db_ms += ms


def add_engine_ms(ms: float) -> None:
    timing = _current_timing.get()
    if timing is not None:
        timing.engine_ms += ms


@contextmanager
def measure_engine() -> Iterator[None]:
    """Measure pure simulation/checker runtime without storing secrets or IDs."""
    t0 = time.perf_counter()
    try:
        yield
    finally:
        add_engine_ms((time.perf_counter() - t0) * 1000.0)


def format_server_timing(total_ms: float, timing: Optional[RequestTiming]) -> str:
    db_ms = timing.db_ms if timing is not None else 0.0
    engine_ms = timing.engine_ms if timing is not None else 0.0
    return (
        f"total;dur={total_ms:.2f}, "
        f"db;dur={db_ms:.2f}, "
        f"engine;dur={engine_ms:.2f}"
    )
