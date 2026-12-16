from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import sessionmaker

from app.db.models import (
    ACTIVE_SESSION_STATUSES,
    ALLOWED_SESSION_TRANSITIONS,
    CleanupStatus,
    SessionModel,
    SessionStatus,
)
from app.simulation.state import LabSimState, dump_state, load_state


class InvalidStateTransitionError(Exception):
    """Raised when an illegal session lifecycle state transition is attempted."""


class OptimisticConcurrencyError(Exception):
    """Raised when a session record was modified concurrently."""


class SessionRepository:
    """Persistence operations and strict state-machine transitions for sessions.

    Works identically against SQLite (dev/test) and Postgres (production).
    Never caches state in process memory.
    """

    def __init__(self, session_factory: sessionmaker) -> None:
        self._session_factory = session_factory

    def create(
        self,
        *,
        session_id: str,
        owner_reference: str,
        owner_token_hash: Optional[str] = None,
        lab_id: str,
        runtime_provider: str,
        created_at: datetime,
        provisioning_deadline_at: datetime,
        sandbox_spec_json: Optional[str] = None,
        initial_status: SessionStatus = "provisioning",
        started_at: Optional[datetime] = None,
        expires_at: Optional[datetime] = None,
        sim_state_json: Optional[str] = None,
        runtime_project_id: Optional[str] = None,
        cleanup_status: CleanupStatus = "pending",
    ) -> SessionModel:
        record = SessionModel(
            id=session_id,
            owner_reference=owner_reference,
            owner_token_hash=owner_token_hash,
            lab_id=lab_id,
            status=initial_status,
            runtime_provider=runtime_provider,
            runtime_project_id=runtime_project_id,
            created_at=created_at,
            provisioning_deadline_at=provisioning_deadline_at,
            started_at=started_at,
            expires_at=expires_at,
            cleanup_status=cleanup_status,
            sandbox_spec_json=sandbox_spec_json,
            sim_state_json=sim_state_json,
            version=1,
        )
        with self._session_factory() as db:
            db.add(record)
            db.commit()
            db.refresh(record)
            return record

    def get(self, session_id: str) -> Optional[SessionModel]:
        with self._session_factory() as db:
            return db.get(SessionModel, session_id)

    def list_for_owner(
        self, owner_reference: str, include_stopped: bool = False
    ) -> list[SessionModel]:
        with self._session_factory() as db:
            stmt = select(SessionModel).where(
                SessionModel.owner_reference == owner_reference
            )
            if not include_stopped:
                stmt = stmt.where(
                    SessionModel.status.in_(tuple(ACTIVE_SESSION_STATUSES))
                )
            return list(db.scalars(stmt).all())

    def count_active(
        self,
        owner_reference: Optional[str] = None,
        *,
        now: Optional[datetime] = None,
    ) -> int:
        with self._session_factory() as db:
            stmt = select(func.count(SessionModel.id)).where(
                SessionModel.status.in_(tuple(ACTIVE_SESSION_STATUSES))
            )
            if owner_reference is not None:
                stmt = stmt.where(SessionModel.owner_reference == owner_reference)
            if now is not None:
                stmt = stmt.where(
                    or_(
                        SessionModel.status.not_in(("provisioning", "booting")),
                        SessionModel.provisioning_deadline_at > now,
                    ),
                    or_(
                        SessionModel.expires_at.is_(None),
                        SessionModel.expires_at > now,
                    ),
                )
            return int(db.scalar(stmt) or 0)

    def list_expired(self, now: datetime) -> list[SessionModel]:
        """Return sessions past active expires_at or stuck past provisioning_deadline_at."""
        with self._session_factory() as db:
            stmt = select(SessionModel).where(
                SessionModel.status.in_(tuple(ACTIVE_SESSION_STATUSES))
            )
            candidates = list(db.scalars(stmt).all())
            expired: list[SessionModel] = []
            for row in candidates:
                if row.status in {"provisioning", "booting"}:
                    if now >= row.provisioning_deadline_at:
                        expired.append(row)
                elif row.expires_at is not None and now >= row.expires_at:
                    expired.append(row)
            return expired

    def list_needing_cleanup(self) -> list[SessionModel]:
        """Return terminated/expired sessions whose runtime cleanup is not yet clean."""
        with self._session_factory() as db:
            stmt = select(SessionModel).where(
                SessionModel.status.in_(("expired", "failed", "stopping", "stopped")),
                SessionModel.cleanup_status.in_(("pending", "in_progress", "incomplete")),
            )
            return list(db.scalars(stmt).all())

    def mark_expired_if_overdue(
        self, session_id: str, now: datetime
    ) -> Optional[SessionModel]:
        """Atomically and idempotently mark an overdue session as expired."""
        with self._session_factory() as db:
            stmt = (
                update(SessionModel)
                .where(
                    SessionModel.id == session_id,
                    SessionModel.status.in_(tuple(ACTIVE_SESSION_STATUSES)),
                    or_(
                        and_(
                            SessionModel.status.in_(("provisioning", "booting")),
                            SessionModel.provisioning_deadline_at <= now,
                        ),
                        and_(
                            SessionModel.expires_at.is_not(None),
                            SessionModel.expires_at <= now,
                        ),
                    ),
                )
                .values(
                    status="expired",
                    ended_at=func.coalesce(SessionModel.ended_at, now),
                    cleanup_status="clean",
                    version=SessionModel.version + 1,
                )
            )
            db.execute(stmt)
            db.commit()
            return db.get(SessionModel, session_id)

    def transition(
        self,
        session_id: str,
        target_status: SessionStatus,
        *,
        now: datetime,
        active_duration_seconds: int = 3600,
        runtime_project_id: Optional[str] = None,
        cleanup_status: Optional[CleanupStatus] = None,
        last_error: Optional[str] = None,
    ) -> SessionModel:
        """Apply a validated state transition while preserving expires_at invariants."""
        with self._session_factory() as db:
            record = db.get(SessionModel, session_id)
            if record is None:
                raise KeyError(f"Session {session_id!r} not found")

            allowed = ALLOWED_SESSION_TRANSITIONS.get(record.status, frozenset())
            if target_status not in allowed:
                raise InvalidStateTransitionError(
                    f"Illegal session transition {record.status!r} -> {target_status!r}"
                )

            expected_version = record.version
            record.status = target_status

            if runtime_project_id is not None:
                record.runtime_project_id = runtime_project_id

            # Start active timer ONLY on first transition to 'ready'.
            # Never extend started_at / expires_at on subsequent reset -> ready transitions.
            if target_status == "ready" and record.started_at is None:
                record.started_at = now
                record.expires_at = now + timedelta(seconds=active_duration_seconds)

            if target_status in {"expired", "failed", "stopped"} and record.ended_at is None:
                record.ended_at = now

            if cleanup_status is not None:
                record.cleanup_status = cleanup_status
            if last_error is not None:
                record.last_error = last_error

            record.version = expected_version + 1
            db.commit()
            db.refresh(record)
            return record

    def update_cleanup_status(
        self,
        session_id: str,
        cleanup_status: CleanupStatus,
        *,
        last_error: Optional[str] = None,
    ) -> SessionModel:
        """Update cleanup_status independently without altering learner-facing status."""
        with self._session_factory() as db:
            record = db.get(SessionModel, session_id)
            if record is None:
                raise KeyError(f"Session {session_id!r} not found")
            record.cleanup_status = cleanup_status
            if last_error is not None:
                record.last_error = last_error
            record.version += 1
            db.commit()
            db.refresh(record)
            return record

    def get_sim_state_json(self, session_id: str) -> Optional[str]:
        """Return serialized simulator state JSON for a session, if stored."""
        with self._session_factory() as db:
            record = db.get(SessionModel, session_id)
            if record is None:
                return None
            return record.sim_state_json

    def save_sim_state_json(
        self,
        session_id: str,
        sim_state_json: Optional[str],
        *,
        expected_version: Optional[int] = None,
    ) -> SessionModel:
        """Persist serialized simulator state JSON with atomic optimistic concurrency check."""
        with self._session_factory() as db:
            if expected_version is not None:
                stmt = (
                    update(SessionModel)
                    .where(
                        SessionModel.id == session_id,
                        SessionModel.version == expected_version,
                    )
                    .values(
                        sim_state_json=sim_state_json,
                        version=expected_version + 1,
                    )
                )
                result = db.execute(stmt)
                if result.rowcount == 0:
                    db.rollback()
                    exists = db.get(SessionModel, session_id)
                    if exists is None:
                        raise KeyError(f"Session {session_id!r} not found")
                    raise OptimisticConcurrencyError(
                        f"Session {session_id!r} modified concurrently "
                        f"(expected v{expected_version}, got v{exists.version})"
                    )
                db.commit()
                refreshed = db.get(SessionModel, session_id)
                assert refreshed is not None
                return refreshed

            record = db.get(SessionModel, session_id)
            if record is None:
                raise KeyError(f"Session {session_id!r} not found")
            record.sim_state_json = sim_state_json
            record.version += 1
            db.commit()
            db.refresh(record)
            return record

    def get_state(self, session_id: str) -> Optional[LabSimState]:
        """Load and validate serialized `LabSimState` for a session."""
        raw = self.get_sim_state_json(session_id)
        if raw is None:
            return None
        return load_state(raw)

    def save_state_if_revision(
        self,
        session_id: str,
        new_state: LabSimState,
        expected_revision: int,
    ) -> bool:
        """Atomically save `new_state` iff stored `LabSimState.revision == expected_revision`."""
        with self._session_factory() as db:
            record = db.get(SessionModel, session_id)
            if record is None or record.sim_state_json is None:
                return False

            current = load_state(record.sim_state_json)
            if current.revision != expected_revision:
                return False

            state_to_store = (
                new_state
                if new_state.revision == expected_revision + 1
                else new_state.model_copy(update={"revision": expected_revision + 1})
            )
            expected_version = record.version
            stmt = (
                update(SessionModel)
                .where(
                    SessionModel.id == session_id,
                    SessionModel.version == expected_version,
                )
                .values(
                    sim_state_json=dump_state(state_to_store),
                    version=expected_version + 1,
                )
            )
            result = db.execute(stmt)
            if result.rowcount == 0:
                db.rollback()
                return False
            db.commit()
            return True

    def reset_sim_state(
        self,
        session_id: str,
        fresh_state: LabSimState,
        *,
        now: datetime,
    ) -> SessionModel:
        """Reset simulator state, clear `flag_released_at`, and increment `reset_count`.

        Preserves `started_at`, `expires_at`, `status`, and `owner_token_hash`.
        """
        for _ in range(2):
            record = self.get(session_id)
            if record is None:
                raise KeyError(f"Session {session_id!r} not found")
            cur_rev = 0
            if record.sim_state_json is not None:
                cur_rev = load_state(record.sim_state_json).revision
            bumped = fresh_state.model_copy(update={"revision": cur_rev + 1})
            expected_version = record.version
            serialized = dump_state(bumped)
            with self._session_factory() as db:
                stmt = (
                    update(SessionModel)
                    .where(
                        SessionModel.id == session_id,
                        SessionModel.version == expected_version,
                    )
                    .values(
                        sim_state_json=serialized,
                        flag_released_at=None,
                        reset_count=SessionModel.reset_count + 1,
                        version=expected_version + 1,
                    )
                )
                result = db.execute(stmt)
                if result.rowcount == 0:
                    db.rollback()
                    continue
                db.commit()
                refreshed = db.get(SessionModel, session_id)
                if refreshed is None:
                    raise KeyError(f"Session {session_id!r} not found")
                return refreshed
        raise OptimisticConcurrencyError(
            f"Concurrent modification during reset for session {session_id!r}"
        )

    def mark_flag_released(self, session_id: str, released_at: datetime) -> SessionModel:
        """Atomically and idempotently set `flag_released_at` once (`WHERE flag_released_at IS NULL`)."""
        with self._session_factory() as db:
            stmt = (
                update(SessionModel)
                .where(
                    SessionModel.id == session_id,
                    SessionModel.flag_released_at.is_(None),
                )
                .values(
                    flag_released_at=released_at,
                    version=SessionModel.version + 1,
                )
            )
            db.execute(stmt)
            db.commit()
            record = db.get(SessionModel, session_id)
            if record is None:
                raise KeyError(f"Session {session_id!r} not found")
            return record

    def cleanup_expired_retention(
        self, cutoff: datetime, *, now: Optional[datetime] = None
    ) -> int:
        """Wipe sim_state_json & owner_token_hash for sessions expired past `cutoff`.

        Preserves minimal audit metadata (`id`, `lab_id`, `status`, timestamps,
        `flag_released_at`, `cleanup_status`).
        """
        eff_now = now or cutoff
        with self._session_factory() as db:
            stmt = (
                update(SessionModel)
                .where(
                    or_(
                        and_(
                            SessionModel.expires_at.is_not(None),
                            SessionModel.expires_at <= cutoff,
                        ),
                        and_(
                            SessionModel.expires_at.is_(None),
                            SessionModel.provisioning_deadline_at <= cutoff,
                        ),
                    ),
                    or_(
                        SessionModel.sim_state_json.is_not(None),
                        SessionModel.owner_token_hash.is_not(None),
                        SessionModel.sandbox_spec_json.is_not(None),
                        SessionModel.status != "stopped",
                    ),
                )
                .values(
                    sim_state_json=None,
                    owner_token_hash=None,
                    sandbox_spec_json=None,
                    status="stopped",
                    cleanup_status="clean",
                    ended_at=func.coalesce(SessionModel.ended_at, eff_now),
                    version=SessionModel.version + 1,
                )
            )
            result = db.execute(stmt)
            db.commit()
            return int(result.rowcount or 0)
