from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Optional

from pydantic import BaseModel, Field

from app.db.models import SessionModel
from app.perf import measure_engine
from app.runtime.base import SessionExpiredError, SessionNotFoundError
from app.schemas.lab import LabDefinition, TaskCheck
from app.services.flag_service import generate_session_flag, verify_session_flag
from app.services.lab_runtime import LabRuntimeService
from app.simulation.state import LabSimState
from app.simulation.tasks import TaskEvaluation, evaluate_tasks

_FLAG_MAP: dict[str, int] = {
    "IGNORECASE": re.IGNORECASE,
    "MULTILINE": re.MULTILINE,
    "DOTALL": re.DOTALL,
}


class TaskCheckState(BaseModel):
    """Live verification status and conditional flag release for a lab session."""

    session_id: str
    completed_task_ids: list[str] = Field(default_factory=list)
    task_results: dict[str, bool] = Field(default_factory=dict)
    task_details: dict[str, TaskEvaluation] = Field(default_factory=dict)
    total_tasks: int = 0
    all_passed: bool = False
    flag: Optional[str] = None
    checking: bool = False
    last_checked_at: Optional[datetime] = None


def evaluate_check(output: str, check: TaskCheck) -> bool:
    """Evaluate a single TaskCheck against observed CLI output."""
    if check.regex is not None:
        flags = 0
        for flag_name in check.flags:
            flags |= _FLAG_MAP.get(flag_name, 0)
        if re.search(check.regex, output, flags) is None:
            return False

    if check.expected is not None and check.expected not in output:
        return False

    return True


class TaskCheckerService:
    """Stateless, synchronous task evaluator backed by DB state."""

    def __init__(
        self,
        runtime: LabRuntimeService,
        hmac_secret: str,
        debounce_seconds: float = 0.0,
    ) -> None:
        self._runtime = runtime
        self._hmac_secret = hmac_secret
        self._debounce_seconds = debounce_seconds

    def evaluate_simulator_state(
        self,
        session_id: str,
        sim_state: LabSimState,
        lab: LabDefinition,
        record: Optional[SessionModel] = None,
        now: Optional[datetime] = None,
    ) -> TaskCheckState:
        """Purely evaluate tasks from `sim_state`; release flag iff `objectives.cross_switch_ping` is set."""
        now_utc = now or self._runtime.now()
        with measure_engine():
            evaluation = evaluate_tasks(sim_state, lab)
        reset_count = record.reset_count if record is not None else 0
        objective_met = bool(sim_state.objectives.cross_switch_ping)

        if objective_met and record is not None and record.flag_released_at is None:
            record = self._runtime.repository.mark_flag_released(session_id, now_utc)

        released_flag: Optional[str] = (
            self.compute_flag_if_passed(session_id, lab, reset_count=reset_count)
            if objective_met
            else None
        )

        return TaskCheckState(
            session_id=session_id,
            completed_task_ids=evaluation.completed_task_ids,
            task_results=evaluation.task_results,
            task_details=evaluation.by_id,
            total_tasks=len(lab.tasks),
            all_passed=evaluation.all_passed,
            flag=released_flag,
            checking=False,
            last_checked_at=now_utc.replace(tzinfo=timezone.utc)
            if now_utc.tzinfo is None
            else now_utc,
        )

    async def get_state(
        self,
        session_id: str,
        owner_id: Optional[str] = None,
        session_token: Optional[str] = None,
    ) -> TaskCheckState:
        """Return current evaluated task state for a session without extending expiry."""
        snap = await self._runtime.get_session(
            session_id, owner_id=owner_id, session_token=session_token
        )
        if snap.status in {"expired", "stopping", "stopped"}:
            raise SessionExpiredError(
                f"Session {session_id!r} is {snap.status} and cannot run task checks"
            )
        return await self.run_checks(session_id)

    async def run_checks(self, session_id: str) -> TaskCheckState:
        """Evaluate simulated lab state synchronously or return locked state for dev_stub."""
        snapshot = await self._runtime.get_session(session_id)
        lab = self._get_session_lab(session_id)
        if lab is None:
            raise SessionNotFoundError(f"Session {session_id!r} not found")

        is_simulator = self._runtime.adapter.provider_name == "simulator"
        if (not is_simulator and not self._runtime.adapter.is_real_emulation) or snapshot.status != "ready":
            return TaskCheckState(
                session_id=session_id,
                completed_task_ids=[],
                task_results={t.id: False for t in lab.tasks},
                total_tasks=len(lab.tasks),
                all_passed=False,
                flag=None,
                checking=False,
                last_checked_at=datetime.now(timezone.utc),
            )

        if is_simulator:
            sim_state = self._runtime.repository.get_state(session_id)
            if sim_state is None:
                raise SessionNotFoundError(
                    f"Simulator state for session {session_id!r} not found"
                )
            record = self._runtime.repository.get(session_id)
            return self.evaluate_simulator_state(session_id, sim_state, lab, record)

        return TaskCheckState(
            session_id=session_id,
            completed_task_ids=[],
            task_results={t.id: False for t in lab.tasks},
            total_tasks=len(lab.tasks),
            all_passed=False,
            flag=None,
            checking=False,
            last_checked_at=datetime.now(timezone.utc),
        )

    async def reset_session(self, session_id: str) -> TaskCheckState:
        """Re-evaluate state immediately after a session reset."""
        return await self.run_checks(session_id)

    async def cleanup_session(self, session_id: str) -> None:
        return None

    async def verify_submitted_flag(
        self,
        session_id: str,
        submitted_flag: str,
        owner_id: Optional[str] = None,
        session_token: Optional[str] = None,
    ) -> tuple[bool, str]:
        """Validate submitted flag against session HMAC once tasks pass (or flag already released)."""
        state = await self.get_state(
            session_id, owner_id=owner_id, session_token=session_token
        )
        lab = self._get_session_lab(session_id)
        if lab is None:
            raise SessionNotFoundError(f"Session {session_id!r} not found")

        if state.flag is None:
            if lab.flag_release.mode == "cross_switch_same_vlan_ping":
                msg = "Release the flag with a qualifying cross-switch same-VLAN ping before submitting."
            else:
                msg = f"Complete all {state.total_tasks} tasks before submitting the flag."
            return (False, msg)

        if verify_session_flag(
            submitted_flag,
            session_id,
            lab,
            self._hmac_secret,
            reset_count=getattr(self._runtime.repository.get(session_id), "reset_count", 0),
        ):
            return True, "Lab completed"
        return False, "Incorrect flag for this session."

    def compute_flag_if_passed(
        self, session_id: str, lab: LabDefinition, reset_count: int = 0
    ) -> str:
        return generate_session_flag(
            session_id, lab, self._hmac_secret, reset_count=reset_count
        )

    async def shutdown(self) -> None:
        return None

    def _get_session_lab(self, session_id: str) -> Optional[LabDefinition]:
        return self._runtime.get_session_lab(session_id)
