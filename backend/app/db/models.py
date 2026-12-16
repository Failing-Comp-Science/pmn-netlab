from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Literal, Optional

from sqlalchemy import DateTime, Integer, String, Text, TypeDecorator
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import Mapped, mapped_column

from app.db.database import Base

SessionStatus = Literal[
    "provisioning",
    "booting",
    "ready",
    "resetting",
    "expired",
    "failed",
    "stopping",
    "stopped",
]

CleanupStatus = Literal[
    "pending",
    "in_progress",
    "clean",
    "incomplete",
    "failed",
]

ACTIVE_SESSION_STATUSES: frozenset[str] = frozenset(
    {"provisioning", "booting", "ready", "resetting"}
)

ALLOWED_SESSION_TRANSITIONS: dict[str, frozenset[str]] = {
    "provisioning": frozenset({"booting", "ready", "failed", "stopping"}),
    "booting": frozenset({"ready", "failed", "expired", "stopping"}),
    "ready": frozenset({"resetting", "expired", "failed", "stopping"}),
    "resetting": frozenset({"ready", "expired", "failed", "stopping"}),
    "expired": frozenset({"stopping", "stopped", "failed"}),
    "failed": frozenset({"stopping", "stopped"}),
    "stopping": frozenset({"stopped", "failed"}),
    "stopped": frozenset(),
}


def utcnow() -> datetime:
    """Return timezone-naive UTC datetime normalized across SQLite and Postgres."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class UTCDateTime(TypeDecorator[datetime]):
    """Stores TIMESTAMPTZ in Postgres and DATETIME in SQLite; returns naive UTC."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect) -> Any:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(DateTime(timezone=True))
        return dialect.type_descriptor(DateTime(timezone=False))

    def process_bind_param(
        self, value: Optional[datetime], dialect: Dialect
    ) -> Optional[datetime]:
        if value is None:
            return None
        if dialect.name == "postgresql":
            if value.tzinfo is None:
                return value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc)
        if value.tzinfo is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value

    def process_result_value(
        self, value: Optional[datetime], dialect: Dialect
    ) -> Optional[datetime]:
        if value is None:
            return None
        if value.tzinfo is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value


class JsonTextType(TypeDecorator[str]):
    """Stores JSONB in Postgres and TEXT in SQLite while preserving `str` API."""

    impl = Text
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect) -> Any:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(postgresql.JSONB(astext_type=Text()))
        return dialect.type_descriptor(Text())

    def process_bind_param(
        self, value: Optional[str], dialect: Dialect
    ) -> Any:
        if value is None:
            return None
        if dialect.name == "postgresql" and isinstance(value, str):
            return json.loads(value)
        return value

    def process_result_value(
        self, value: Any, dialect: Dialect
    ) -> Optional[str]:
        if value is None:
            return None
        if isinstance(value, str):
            return value
        return json.dumps(value)


class SessionModel(Base):
    """Persistent session lifecycle, state, and cleanup record."""

    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner_reference: Mapped[str] = mapped_column(String(128), index=True)
    owner_token_hash: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    lab_id: Mapped[str] = mapped_column(String(128), index=True)
    status: Mapped[str] = mapped_column(String(32), index=True)
    runtime_provider: Mapped[str] = mapped_column(String(32))
    runtime_project_id: Mapped[Optional[str]] = mapped_column(
        String(128), nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    provisioning_deadline_at: Mapped[datetime] = mapped_column(UTCDateTime)
    started_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True, index=True)
    ended_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)

    cleanup_status: Mapped[str] = mapped_column(String(32), default="pending")
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    sandbox_spec_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    sim_state_json: Mapped[Optional[str]] = mapped_column(JsonTextType, nullable=True)
    flag_released_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    reset_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1)


class RateLimitBucketModel(Base):
    """Durable fixed-window rate-limit counter table."""

    __tablename__ = "rate_limits"

    bucket_key: Mapped[str] = mapped_column(String(255), primary_key=True)
    window_start: Mapped[int] = mapped_column(Integer, nullable=False)
    count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
