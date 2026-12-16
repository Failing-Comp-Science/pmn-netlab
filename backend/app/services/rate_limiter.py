from __future__ import annotations

import math
import time
from collections import deque
from typing import Callable

from sqlalchemy import text
from sqlalchemy.orm import sessionmaker


class SlidingWindowRateLimiter:
    """In-memory per-key sliding-window rate limiter (kept for standalone unit tests)."""

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        window_seconds: float = 60.0,
    ) -> None:
        self._clock = clock
        self._window_seconds = window_seconds
        self._buckets: dict[str, deque[float]] = {}

    def check(self, key: str, limit: int) -> tuple[bool, int]:
        """Record an attempt for key if under limit; return (allowed, retry_after_sec)."""
        if limit <= 0:
            return True, 0

        now = self._clock()
        cutoff = now - self._window_seconds
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = deque()
            self._buckets[key] = bucket

        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

        if len(bucket) >= limit:
            retry_after = max(1, math.ceil(self._window_seconds - (now - bucket[0])))
            return False, retry_after

        bucket.append(now)
        return True, 0

    def reset(self) -> None:
        """Clear all recorded rate-limit buckets."""
        self._buckets.clear()


class DurableRateLimiter:
    """Database-backed fixed-window rate limiter safe across serverless instances."""

    def __init__(
        self,
        session_factory: sessionmaker,
        *,
        window_seconds: int = 60,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._session_factory = session_factory
        self._window_seconds = max(1, int(window_seconds))
        self._clock = clock

    def check(self, key: str, limit: int) -> tuple[bool, int]:
        """Atomically increment counter for `(key, bucket)` and enforce `limit`."""
        if limit <= 0:
            return True, 0

        now = self._clock()
        window_start = int(now // self._window_seconds) * self._window_seconds
        retry_after = max(1, math.ceil((window_start + self._window_seconds) - now))

        upsert_sql = text(
            """
            INSERT INTO rate_limits (bucket_key, window_start, count)
            VALUES (:bucket_key, :window_start, 1)
            ON CONFLICT (bucket_key) DO UPDATE SET
                count = CASE
                    WHEN rate_limits.window_start = :window_start THEN rate_limits.count + 1
                    ELSE 1
                END,
                window_start = :window_start
            RETURNING count
            """
        )

        with self._session_factory() as db:
            row = db.execute(
                upsert_sql,
                {"bucket_key": key, "window_start": window_start},
            ).fetchone()
            db.commit()
            current_count = int(row[0]) if row is not None else 1

        if current_count > limit:
            return False, retry_after
        return True, 0

    def reset(self) -> None:
        """Clear all stored rate-limit counters."""
        with self._session_factory() as db:
            db.execute(text("DELETE FROM rate_limits"))
            db.commit()
