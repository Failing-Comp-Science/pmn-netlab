from __future__ import annotations

import time

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from sqlalchemy.pool import StaticPool

from app.perf import add_db_ms


class Base(DeclarativeBase):
    """SQLAlchemy declarative base for NetLab database models."""


def normalize_database_url(database_url: str) -> str:
    """Normalize Postgres URLs (e.g. Vercel/Neon `postgres://`) to `postgresql+psycopg://`."""
    url = database_url.strip()
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


def is_sqlite_url(database_url: str) -> bool:
    return database_url.strip().lower().startswith("sqlite")


def create_db_engine(database_url: str) -> Engine:
    """Create a SQLAlchemy engine configured for SQLite (dev/test) or serverless Postgres."""
    normalized = normalize_database_url(database_url)
    connect_args: dict[str, object] = {}
    kwargs: dict[str, object] = {"future": True}

    if is_sqlite_url(normalized):
        connect_args["check_same_thread"] = False
        if normalized in {"sqlite://", "sqlite:///:memory:"}:
            kwargs["poolclass"] = StaticPool
    else:
        # Serverless functions connect through Supavisor / PgBouncer transaction pooling.
        # Keep a tiny per-worker pool with pre-ping + 180s recycle so warm Fluid Compute
        # instances reuse TLS+SCRAM connections across queries without exhausting slots.
        kwargs["pool_size"] = 2
        kwargs["max_overflow"] = 3
        kwargs["pool_pre_ping"] = True
        kwargs["pool_recycle"] = 180
        connect_args["connect_timeout"] = 10
        # Disable psycopg3 implicit server-side prepared statements when
        # connecting through transaction-mode poolers (e.g. Supabase Supavisor :6543).
        connect_args["prepare_threshold"] = None

    engine = create_engine(normalized, connect_args=connect_args, **kwargs)

    @event.listens_for(engine, "before_cursor_execute")
    def _before_cursor_execute(
        conn, cursor, statement, parameters, context, executemany
    ):  # type: ignore[no-untyped-def]
        conn.info.setdefault("_query_start_time", []).append(time.perf_counter())

    @event.listens_for(engine, "after_cursor_execute")
    def _after_cursor_execute(
        conn, cursor, statement, parameters, context, executemany
    ):  # type: ignore[no-untyped-def]
        stack = conn.info.get("_query_start_time")
        if stack:
            add_db_ms((time.perf_counter() - stack.pop()) * 1000.0)

    return engine


def create_session_factory(engine: Engine) -> sessionmaker:
    """Create a sessionmaker bound to the provided engine."""
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
