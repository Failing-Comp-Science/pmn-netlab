from __future__ import annotations

import contextlib
import hashlib
import hmac
import ipaddress
import logging
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from pydantic import BaseModel, Field

from app.config import Settings
from app.db.models import SessionModel, utcnow
from app.db.repository import SessionRepository
from app.runtime.base import (
    AdapterExecutionError,
    ConsoleEndpoint,
    LabNotFoundError,
    MaxSessionsExceededError,
    NetworkRuntimeProvider,
    NodeNotFoundError,
    NodeRuntimeInfo,
    ProvisionSessionSpec,
    RuntimeConfigurationError,
    SessionExpiredError,
    SessionNotFoundError,
    SessionOwnershipError,
)
from app.runtime.simulator_adapter import SimulatorRuntimeAdapter
from app.schemas.lab import (
    FlagConfig,
    LabDefinition,
    LabLink,
    LabMetadata,
    LabNode,
    LabTask,
    TaskCheck,
    TopologyGroup,
    is_pc_node_type,
    is_switch_node_type,
)
from app.services.lab_loader import LabLoaderError, get_lab_by_id
from app.perf import measure_engine
from app.services.flag_service import generate_session_flag
from app.services.pc_commands import (
    PcOperationResult,
    format_pc_output,
    parse_pc_command,
)
from app.simulation.pc_cli import PcCommandResult
from app.simulation.state import TerminalContext, dump_state, initial_lab_state, load_state
from app.simulation.switch_cli import SwitchCommandResult
from app.simulation.tasks import evaluate_tasks

logger = logging.getLogger("netlab.runtime")


class SessionSnapshot(BaseModel):
    """Serializable state of a persisted lab session."""

    session_id: str
    lab_id: str
    driver: str
    status: str
    cleanup_status: str
    is_real_emulation: bool
    nodes: dict[str, NodeRuntimeInfo] = Field(default_factory=dict)
    created_at: datetime
    provisioning_deadline_at: datetime
    started_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    active_duration_seconds: int = 3600
    last_error: Optional[str] = None
    session_token: Optional[str] = None
    revision: Optional[int] = None
    task_states: Optional[dict[str, Any]] = None
    flag: Optional[str] = None
    server_time: Optional[datetime] = None


def hash_session_token(token: str) -> str:
    """Compute a SHA-256 hex digest for storing capability tokens."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class SandboxTopologyPayload(BaseModel):
    """Inline free-form topology payload for Sandbox sessions."""

    title: str = "Untitled"
    nodes: list[LabNode]
    links: list[LabLink] = Field(default_factory=list)
    groups: list[TopologyGroup] = Field(default_factory=list)
    startup_configs: dict[str, str] = Field(default_factory=dict)


def build_runtime_provider(
    app_settings: Settings,
    repository: Optional[SessionRepository] = None,
) -> NetworkRuntimeProvider:
    """Instantiate the configured runtime provider; reject dev_stub in production."""
    env = app_settings.environment.strip().lower()
    driver = app_settings.runtime_driver

    if driver == "simulator":
        return SimulatorRuntimeAdapter(repository=repository)

    if driver == "dev_stub":
        if env == "production":
            raise RuntimeConfigurationError(
                "Refusing to start in production with dev_stub runtime adapter. "
                "Use simulator or configure a verified runtime provider."
            )
        from app.runtime.dev_stub_adapter import DevStubRuntimeAdapter

        return DevStubRuntimeAdapter()

    if driver == "cml":
        from app.runtime.provider_stubs import CmlRuntimeAdapter

        return CmlRuntimeAdapter()

    if driver == "gns3":
        from app.runtime.provider_stubs import Gns3RuntimeAdapter

        return Gns3RuntimeAdapter()

    if driver == "containerlab":
        from app.runtime.containerlab_adapter import ContainerlabAdapter

        return ContainerlabAdapter(
            workdir=app_settings.runtime_workdir,
            containerlab_bin=app_settings.containerlab_bin,
            switch_cpu_limit=app_settings.container_cpu_limit_switch,
            switch_memory_limit=app_settings.container_memory_limit_switch,
            host_cpu_limit=app_settings.container_cpu_limit_host,
            host_memory_limit=app_settings.container_memory_limit_host,
        )

    raise RuntimeConfigurationError(f"Unsupported runtime driver: {driver!r}")


class LabRuntimeService:
    """Stateless session lifecycle manager backed by durable DB persistence."""

    def __init__(
        self,
        provider: NetworkRuntimeProvider,
        repository: SessionRepository,
        labs_dir: Path,
        max_concurrent_sessions: int = 10,
        max_sessions_per_client: int = 6,
        active_duration_seconds: int = 3600,
        provisioning_timeout_seconds: int = 300,
        reaper_interval_seconds: int = 15,
        utc_clock: Callable[[], datetime] = utcnow,
        flag_hmac_secret: Optional[str] = None,
    ) -> None:
        self._provider = provider
        self._repo = repository
        self._labs_dir = labs_dir
        self._max_concurrent_sessions = max_concurrent_sessions
        self._max_sessions_per_client = max_sessions_per_client
        self._active_duration_seconds = active_duration_seconds
        self._provisioning_timeout_seconds = provisioning_timeout_seconds
        self._reaper_interval_seconds = reaper_interval_seconds
        self._utc_clock = utc_clock
        self._flag_hmac_secret = flag_hmac_secret

    @property
    def adapter(self) -> NetworkRuntimeProvider:
        return self._provider

    @property
    def repository(self) -> SessionRepository:
        return self._repo

    def now(self) -> datetime:
        dt = self._utc_clock()
        if dt.tzinfo is not None:
            return dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt

    async def create_session(
        self, lab_id: str, owner_id: str = "anonymous"
    ) -> SessionSnapshot:
        """Create and provision an isolated lab session with a fixed 3600s deadline."""
        try:
            lab = get_lab_by_id(self._labs_dir, lab_id)
        except LabLoaderError as exc:
            raise LabNotFoundError(str(exc)) from exc

        if lab is None:
            raise LabNotFoundError(f"Lab {lab_id!r} not found")

        return await self._start_lab_instance(lab, owner_id=owner_id)

    async def create_sandbox_session(
        self, payload: SandboxTopologyPayload, owner_id: str = "anonymous"
    ) -> SessionSnapshot:
        """Start a free-form Sandbox session persisted to the database."""
        if not payload.nodes:
            raise LabNotFoundError("Sandbox topology must contain at least one node")

        synthetic_lab = LabDefinition(
            schema_version=2,
            metadata=LabMetadata(
                id="sandbox-freeform",
                title=payload.title or "Untitled",
                objective="Free-form Sandbox topology session.",
            ),
            active_duration_seconds=self._active_duration_seconds,
            provisioning_timeout_seconds=self._provisioning_timeout_seconds,
            groups=payload.groups,
            nodes=payload.nodes,
            links=payload.links,
            bootstrap_configs=payload.startup_configs,
            tasks=[
                LabTask(
                    id="freeform-1",
                    title="Free-form sandbox session",
                    checks=[
                        TaskCheck(
                            device=payload.nodes[0].name,
                            command="help",
                            regex=".*",
                        )
                    ],
                )
            ],
            flag=FlagConfig(template="NETLAB{sandbox_{hmac}}", hmac_length=12),
        )
        return await self._start_lab_instance(
            synthetic_lab,
            owner_id=owner_id,
            sandbox_spec_json=payload.model_dump_json(),
        )

    async def _start_lab_instance(
        self,
        lab: LabDefinition,
        owner_id: str,
        sandbox_spec_json: Optional[str] = None,
    ) -> SessionSnapshot:
        now = self._utc_clock()
        prov_timeout = lab.provisioning_timeout_seconds or self._provisioning_timeout_seconds
        active_duration = lab.active_duration_seconds or self._active_duration_seconds

        if self._repo.count_active(now=now) >= self._max_concurrent_sessions:
            raise MaxSessionsExceededError(
                f"Maximum concurrent sessions ({self._max_concurrent_sessions}) reached"
            )
        if (
            owner_id
            and self._max_sessions_per_client > 0
            and self._repo.count_active(owner_reference=owner_id, now=now)
            >= self._max_sessions_per_client
        ):
            raise MaxSessionsExceededError(
                f"Per-client session limit ({self._max_sessions_per_client}) reached"
            )

        session_id = uuid.uuid4().hex[:16]
        session_token = secrets.token_urlsafe(32)

        # Simulator sessions have no provisioning phase: start ready with fixed deadline
        if isinstance(self._provider, SimulatorRuntimeAdapter):
            expires_at = now + timedelta(seconds=active_duration)
            record = self._repo.create(
                session_id=session_id,
                owner_reference=owner_id,
                owner_token_hash=hash_session_token(session_token),
                lab_id=lab.metadata.id,
                runtime_provider=self._provider.provider_name,
                created_at=now,
                provisioning_deadline_at=now + timedelta(seconds=prov_timeout),
                sandbox_spec_json=sandbox_spec_json,
                initial_status="ready",
                started_at=now,
                expires_at=expires_at,
                sim_state_json=dump_state(initial_lab_state()),
                runtime_project_id=f"sim-{session_id}",
                cleanup_status="clean",
            )
            nodes = self._nodes_for_lab(lab, record_status=record.status)
            logger.info("Session ready", extra={"session_id": session_id})
            return self._to_snapshot(record, nodes, lab, session_token=session_token)

        record = self._repo.create(
            session_id=session_id,
            owner_reference=owner_id,
            owner_token_hash=hash_session_token(session_token),
            lab_id=lab.metadata.id,
            runtime_provider=self._provider.provider_name,
            created_at=now,
            provisioning_deadline_at=now + timedelta(seconds=prov_timeout),
            sandbox_spec_json=sandbox_spec_json,
        )

        spec = ProvisionSessionSpec(
            session_id=session_id,
            lab=lab,
            timeout_seconds=prov_timeout,
        )
        try:
            prov_result = await self._provider.provision_session(spec)
            now_boot = self._utc_clock()
            self._repo.transition(
                session_id,
                "booting",
                now=now_boot,
                runtime_project_id=prov_result.runtime_reference,
            )
            now_ready = self._utc_clock()
            record = self._repo.transition(
                session_id,
                "ready",
                now=now_ready,
                active_duration_seconds=active_duration,
                runtime_project_id=prov_result.runtime_reference,
            )
            logger.info("Session ready", extra={"session_id": session_id})
            return self._to_snapshot(
                record, prov_result.nodes, lab, session_token=session_token
            )
        except Exception as exc:
            err_msg = str(exc)
            fail_now = self._utc_clock()
            with contextlib.suppress(Exception):
                self._repo.transition(
                    session_id,
                    "failed",
                    now=fail_now,
                    last_error=err_msg,
                    cleanup_status="in_progress",
                )
            await self._perform_cleanup(session_id, None)
            raise

    def resolve_lab_for_record(self, record: SessionModel) -> Optional[LabDefinition]:
        """Load LabDefinition for a persisted record (pure, zero instance caching)."""
        if record.sandbox_spec_json:
            payload = SandboxTopologyPayload.model_validate_json(
                record.sandbox_spec_json
            )
            return LabDefinition(
                schema_version=2,
                metadata=LabMetadata(
                    id="sandbox-freeform",
                    title=payload.title or "Untitled",
                    objective="Free-form Sandbox topology session.",
                ),
                active_duration_seconds=self._active_duration_seconds,
                provisioning_timeout_seconds=self._provisioning_timeout_seconds,
                groups=payload.groups,
                nodes=payload.nodes,
                links=payload.links,
                bootstrap_configs=payload.startup_configs,
                tasks=[
                    LabTask(
                        id="freeform-1",
                        title="Free-form sandbox session",
                        checks=[
                            TaskCheck(
                                device=payload.nodes[0].name,
                                command="help",
                                regex=".*",
                            )
                        ],
                    )
                ],
                flag=FlagConfig(template="NETLAB{sandbox_{hmac}}", hmac_length=12),
            )

        return get_lab_by_id(self._labs_dir, record.lab_id)

    def get_session_lab(self, session_id: str) -> Optional[LabDefinition]:
        record = self._repo.get(session_id)
        if record is None:
            return None
        return self.resolve_lab_for_record(record)

    async def get_session(
        self,
        session_id: str,
        owner_id: Optional[str] = None,
        session_token: Optional[str] = None,
    ) -> SessionSnapshot:
        """Fetch session from authoritative DB without extending expires_at."""
        record = self._require_owned_record(
            session_id, owner_id=owner_id, session_token=session_token
        )
        record = await self._enforce_expiry_if_needed(record)
        lab = self.resolve_lab_for_record(record)
        nodes = self._nodes_for_lab(lab, record_status=record.status)
        return self._to_snapshot(record, nodes, lab)

    async def list_sessions(
        self, owner_id: str = "anonymous"
    ) -> list[SessionSnapshot]:
        records = self._repo.list_for_owner(owner_id, include_stopped=False)
        result: list[SessionSnapshot] = []
        for rec in records:
            rec = await self._enforce_expiry_if_needed(rec)
            if rec.status in {"expired", "stopping", "stopped"}:
                continue
            lab = self.resolve_lab_for_record(rec)
            nodes = self._nodes_for_lab(lab, record_status=rec.status)
            result.append(self._to_snapshot(rec, nodes, lab))
        return result

    async def validate_session_access(
        self,
        session_id: str,
        owner_id: Optional[str] = None,
        session_token: Optional[str] = None,
    ) -> tuple[SessionModel, LabDefinition]:
        """Validate ownership, active deadline (lazy expiry -> 410), and ready status."""
        record = self._require_owned_record(
            session_id, owner_id=owner_id, session_token=session_token
        )
        record = await self._enforce_expiry_if_needed(record)

        if record.status in {"expired", "stopping", "stopped"}:
            raise SessionExpiredError(
                f"Session {session_id!r} is {record.status} and cannot accept operations"
            )
        if record.status != "ready":
            raise AdapterExecutionError(
                f"Session {session_id!r} is in state {record.status!r}, expected 'ready'"
            )

        lab = self.resolve_lab_for_record(record)
        if lab is None:
            raise LabNotFoundError(f"Lab definition missing for session {session_id!r}")
        return record, lab

    async def validate_device_operation(
        self,
        session_id: str,
        node_id: str,
        owner_id: Optional[str] = None,
        session_token: Optional[str] = None,
    ) -> tuple[SessionModel, LabDefinition]:
        """Validate ownership, ready status, active deadline, and node membership."""
        record, lab = await self.validate_session_access(
            session_id, owner_id=owner_id, session_token=session_token
        )
        if not any(n.name == node_id for n in lab.nodes):
            raise NodeNotFoundError(
                f"Node {node_id!r} does not belong to session {session_id!r}"
            )
        return record, lab

    async def open_device_console(
        self,
        session_id: str,
        node_id: str,
        owner_id: Optional[str] = None,
        session_token: Optional[str] = None,
    ) -> ConsoleEndpoint:
        await self.validate_device_operation(
            session_id, node_id, owner_id=owner_id, session_token=session_token
        )
        return await self._provider.open_device_console(session_id, node_id)

    async def execute_pc_command(
        self,
        session_id: str,
        node_id: str,
        raw_command: str,
        owner_id: Optional[str] = None,
        session_token: Optional[str] = None,
    ) -> tuple[PcOperationResult, str]:
        """Parse, execute via endpoint provider, and format a Lab PC command."""
        _, lab = await self.validate_device_operation(
            session_id, node_id, owner_id=owner_id, session_token=session_token
        )
        cidrs: list[str] = []
        for n in lab.nodes:
            if n.addressing is not None:
                net = str(
                    ipaddress.IPv4Network(
                        f"{n.addressing.ip}/{n.addressing.prefix_len}", strict=False
                    )
                )
                if net not in cidrs:
                    cidrs.append(net)
        op = parse_pc_command(raw_command, permitted_cidrs=cidrs or None)
        result = await self._provider.execute_pc_operation(session_id, node_id, op)
        formatted = format_pc_output(result)
        return result, formatted

    async def execute_switch_command(
        self,
        session_id: str,
        node_id: str,
        terminal_context: TerminalContext,
        raw_command: str,
        owner_id: Optional[str] = None,
        session_token: Optional[str] = None,
        *,
        preloaded_lab: Optional[LabDefinition] = None,
        preloaded_state: Optional[LabSimState] = None,
    ) -> SwitchCommandResult:
        """Execute a simulated switch CLI command via load-modify-save CAS."""
        if preloaded_lab is not None:
            lab = preloaded_lab
        else:
            _, lab = await self.validate_device_operation(
                session_id, node_id, owner_id=owner_id, session_token=session_token
            )
        node = next((n for n in lab.nodes if n.name == node_id), None)
        if node is None or not is_switch_node_type(node.type):
            raise NodeNotFoundError(
                f"Switch node {node_id!r} not found in session {session_id!r}"
            )
        if not isinstance(self._provider, SimulatorRuntimeAdapter):
            raise AdapterExecutionError(
                f"Switch command execution requires 'simulator' runtime, active driver is {self._provider.provider_name!r}."
            )
        return await self._provider.execute_switch_command(
            session_id, node_id, terminal_context, raw_command, preloaded_state=preloaded_state
        )

    async def execute_pc_cli(
        self,
        session_id: str,
        node_id: str,
        raw_command: str,
        owner_id: Optional[str] = None,
        session_token: Optional[str] = None,
        *,
        preloaded_lab: Optional[LabDefinition] = None,
        preloaded_state: Optional[LabSimState] = None,
    ) -> PcCommandResult:
        """Execute a simulated cmd-style PC command via load-modify-save CAS."""
        if preloaded_lab is not None:
            lab = preloaded_lab
        else:
            _, lab = await self.validate_device_operation(
                session_id, node_id, owner_id=owner_id, session_token=session_token
            )
        node = next((n for n in lab.nodes if n.name == node_id), None)
        if node is None or not is_pc_node_type(node.type):
            raise NodeNotFoundError(
                f"PC node {node_id!r} not found in session {session_id!r}"
            )
        if not isinstance(self._provider, SimulatorRuntimeAdapter):
            raise AdapterExecutionError(
                f"PC CLI simulation requires 'simulator' runtime, active driver is {self._provider.provider_name!r}."
            )
        return await self._provider.execute_pc_cli(
            session_id, node_id, raw_command, preloaded_state=preloaded_state
        )

    async def reset_session(
        self,
        session_id: str,
        owner_id: Optional[str] = None,
        session_token: Optional[str] = None,
    ) -> SessionSnapshot:
        """Reset session to initial state and clear released flag WITHOUT extending expires_at."""
        record, lab = await self.validate_session_access(
            session_id, owner_id=owner_id, session_token=session_token
        )
        now = self._utc_clock()

        if isinstance(self._provider, SimulatorRuntimeAdapter):
            updated = self._repo.reset_sim_state(
                session_id, initial_lab_state(), now=now
            )
            nodes = self._nodes_for_lab(lab, record_status=updated.status)
            logger.info("Session reset", extra={"session_id": session_id})
            return self._to_snapshot(updated, nodes, lab)

        self._repo.transition(session_id, "resetting", now=now)
        spec = ProvisionSessionSpec(
            session_id=session_id,
            lab=lab,
            timeout_seconds=lab.provisioning_timeout_seconds
            or self._provisioning_timeout_seconds,
        )
        try:
            prov_result = await self._provider.reset_session(session_id, spec)
            now_done = self._utc_clock()
            record = self._repo.transition(
                session_id,
                "ready",
                now=now_done,
                runtime_project_id=prov_result.runtime_reference,
            )
            logger.info("Session reset", extra={"session_id": session_id})
            return self._to_snapshot(record, prov_result.nodes, lab)
        except Exception as exc:
            self._repo.transition(
                session_id,
                "failed",
                now=self._utc_clock(),
                last_error=str(exc),
            )
            raise

    async def stop_session(
        self,
        session_id: str,
        owner_id: Optional[str] = None,
        session_token: Optional[str] = None,
    ) -> SessionSnapshot:
        """Stop a session and mark cleanup state."""
        record = self._require_owned_record(
            session_id, owner_id=owner_id, session_token=session_token
        )
        if record.status not in {"stopping", "stopped"}:
            record = self._repo.transition(
                session_id,
                "stopping",
                now=self._utc_clock(),
                cleanup_status="in_progress",
            )
        record = await self._perform_cleanup(session_id, record.runtime_project_id)
        lab = self.resolve_lab_for_record(record)
        return self._to_snapshot(record, {}, lab)

    async def cleanup_expired_sessions(self) -> list[str]:
        """On-demand expiry pass (used by tests or explicit maintenance; no background thread)."""
        now = self._utc_clock()
        expired_records = self._repo.list_expired(now)
        expired_ids: list[str] = []

        for rec in expired_records:
            latest = self._repo.get(rec.id)
            if latest is None or latest.status in {"expired", "stopping", "stopped"}:
                continue
            self._repo.transition(
                latest.id,
                "expired",
                now=now,
                cleanup_status="in_progress",
            )
            self._repo.transition(
                latest.id,
                "stopping",
                now=self._utc_clock(),
                cleanup_status="in_progress",
            )
            await self._perform_cleanup(latest.id, latest.runtime_project_id)
            expired_ids.append(latest.id)

        for rec in self._repo.list_needing_cleanup():
            if rec.id in expired_ids:
                continue
            await self._perform_cleanup(rec.id, rec.runtime_project_id)

        return expired_ids

    async def _perform_cleanup(
        self, session_id: str, runtime_ref: Optional[str]
    ) -> SessionModel:
        record = self._repo.get(session_id)
        assert record is not None
        ref = (
            runtime_ref
            or record.runtime_project_id
            or f"{self._provider.provider_name}-{session_id}"
        )

        try:
            await self._provider.destroy_session(session_id, ref)
            inspect_res = await self._provider.inspect_cleanup(ref)
            if inspect_res.clean:
                if record.status != "stopped":
                    record = self._repo.transition(
                        session_id,
                        "stopped",
                        now=self._utc_clock(),
                        cleanup_status="clean",
                    )
                else:
                    record = self._repo.update_cleanup_status(session_id, "clean")
            else:
                record = self._repo.update_cleanup_status(
                    session_id,
                    "incomplete",
                    last_error="Remaining resources: "
                    + ", ".join(inspect_res.remaining_resources),
                )
        except Exception as exc:
            record = self._repo.update_cleanup_status(
                session_id, "incomplete", last_error=str(exc)
            )
        return record

    async def _enforce_expiry_if_needed(
        self, record: SessionModel
    ) -> SessionModel:
        now = self.now()
        is_overdue = (
            record.status in {"provisioning", "booting"}
            and now >= record.provisioning_deadline_at
        ) or (
            record.status in {"ready", "resetting"}
            and record.expires_at is not None
            and now >= record.expires_at
        )
        if not is_overdue:
            return record

        if isinstance(self._provider, SimulatorRuntimeAdapter):
            updated = self._repo.mark_expired_if_overdue(record.id, now)
            if updated is None:
                raise SessionNotFoundError(f"Session {record.id!r} not found")
            return updated

        latest = self._repo.get(record.id)
        if latest is None:
            raise SessionNotFoundError(f"Session {record.id!r} not found")
        if latest.status not in {"expired", "stopping", "stopped", "failed"}:
            latest = self._repo.transition(
                latest.id,
                "expired",
                now=now,
                cleanup_status="in_progress",
            )
            self._repo.transition(
                latest.id,
                "stopping",
                now=self._utc_clock(),
                cleanup_status="in_progress",
            )
            latest = await self._perform_cleanup(latest.id, latest.runtime_project_id)
        return latest

    def _require_owned_record(
        self,
        session_id: str,
        owner_id: Optional[str],
        session_token: Optional[str] = None,
    ) -> SessionModel:
        record = self._repo.get(session_id)
        if record is None:
            raise SessionNotFoundError(f"Session {session_id!r} not found")
        if session_token is not None:
            token_hash = hash_session_token(session_token)
            if not record.owner_token_hash or not hmac.compare_digest(
                record.owner_token_hash, token_hash
            ):
                raise SessionOwnershipError(
                    f"Invalid session capability token for {session_id!r}"
                )
            return record
        if owner_id is not None:
            if owner_id == "__anonymous__":
                raise SessionOwnershipError(
                    f"Session {session_id!r} requires owner credentials"
                )
            if record.owner_reference and record.owner_reference != owner_id:
                raise SessionOwnershipError(
                    f"Session {session_id!r} belongs to another client"
                )
        return record

    def _nodes_for_lab(
        self, lab: Optional[LabDefinition], record_status: str = "stopped"
    ) -> dict[str, NodeRuntimeInfo]:
        if lab is None:
            return {}
        is_sim_ready = (
            self._provider.provider_name == "simulator" and record_status == "ready"
        )
        node_status = "running" if is_sim_ready else "stopped"
        transport = (
            "simulator"
            if self._provider.provider_name == "simulator"
            else "dev_stub"
        )
        return {
            n.name: NodeRuntimeInfo(
                name=n.name,
                type=n.type,
                status=node_status,
                console=ConsoleEndpoint(
                    node_name=n.name,
                    transport=transport,
                    host="127.0.0.1",
                    port=0,
                    status=node_status,
                    is_real_emulation=self._provider.is_real_emulation,
                ),
            )
            for n in lab.nodes
        }

    def _to_snapshot(
        self,
        record: SessionModel,
        nodes: dict[str, NodeRuntimeInfo],
        lab: Optional[LabDefinition],
        session_token: Optional[str] = None,
    ) -> SessionSnapshot:
        now_utc = self.now()
        server_time = (
            now_utc.replace(tzinfo=timezone.utc)
            if now_utc.tzinfo is None
            else now_utc
        )
        revision: Optional[int] = None
        task_states_payload: Optional[dict[str, Any]] = None
        released_flag: Optional[str] = None

        if (
            self._provider.provider_name == "simulator"
            and record.sim_state_json is not None
            and lab is not None
        ):
            sim_state = load_state(record.sim_state_json)
            revision = sim_state.revision
            with measure_engine():
                evaluation = evaluate_tasks(sim_state, lab)
            objective_met = bool(sim_state.objectives.cross_switch_ping)
            if objective_met and self._flag_hmac_secret:
                released_flag = generate_session_flag(
                    record.id,
                    lab,
                    self._flag_hmac_secret,
                    reset_count=record.reset_count,
                )
            task_states_payload = {
                "session_id": record.id,
                "completed_task_ids": evaluation.completed_task_ids,
                "task_results": evaluation.task_results,
                "task_details": {
                    k: v.model_dump(mode="json") for k, v in evaluation.by_id.items()
                },
                "total_tasks": len(lab.tasks),
                "all_passed": evaluation.all_passed,
                "flag": released_flag,
                "checking": False,
                "last_checked_at": server_time.isoformat(),
            }

        return SessionSnapshot(
            session_id=record.id,
            lab_id=record.lab_id,
            driver=record.runtime_provider,
            status=record.status,
            cleanup_status=record.cleanup_status,
            is_real_emulation=self._provider.is_real_emulation,
            nodes=nodes,
            created_at=record.created_at,
            provisioning_deadline_at=record.provisioning_deadline_at,
            started_at=record.started_at,
            expires_at=record.expires_at,
            ended_at=record.ended_at,
            active_duration_seconds=(
                lab.active_duration_seconds
                if lab is not None
                else self._active_duration_seconds
            ),
            last_error=record.last_error,
            session_token=session_token,
            revision=revision,
            task_states=task_states_payload,
            flag=released_flag,
            server_time=server_time,
        )

    async def shutdown(self) -> None:
        return None
