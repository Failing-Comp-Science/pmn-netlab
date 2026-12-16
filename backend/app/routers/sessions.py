from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field, model_validator

from app.db.repository import OptimisticConcurrencyError
from app.runtime.base import (
    AdapterExecutionError,
    LabNotFoundError,
    MaxSessionsExceededError,
    NodeNotFoundError,
    RuntimeErrorBase,
    RuntimeUnavailableError,
    SessionExpiredError,
    SessionNotFoundError,
    SessionOwnershipError,
    UnresolvedPortMappingError,
)
from app.schemas.lab import is_pc_node_type
from app.services.lab_runtime import (
    LabRuntimeService,
    SandboxTopologyPayload,
    SessionSnapshot,
)
from app.services.task_checker import TaskCheckState, TaskCheckerService
from app.simulation.pc_cli import OutputLine
from app.simulation.state import LabSimState, TerminalContext, load_state

router = APIRouter(prefix="/api/sessions", tags=["sessions"])

ANON_COOKIE_NAME = "netlab_anon_id"
_PO_NAME_RE = re.compile(r"^Port-channel(\d+)$")
_SVI_NAME_RE = re.compile(r"^Vlan(\d+)$")


class CreateSessionRequest(BaseModel):
    """Payload to start a new isolated lab or free-form Sandbox session."""

    lab_id: Optional[str] = Field(default=None, min_length=1)
    sandbox: Optional[SandboxTopologyPayload] = None

    @model_validator(mode="after")
    def validate_source(self) -> CreateSessionRequest:
        if not self.lab_id and self.sandbox is None:
            raise ValueError("Must provide either 'lab_id' or 'sandbox'")
        return self


class NodeCommandRequest(BaseModel):
    """Stateless HTTPS command request carrying client-held terminal context."""

    command: str = Field(..., max_length=512)
    terminal_context: TerminalContext = Field(default_factory=TerminalContext)


class NodeCommandResponse(BaseModel):
    """Stateless command response with output lines, updated context, and task state."""

    output_lines: list[OutputLine] = Field(default_factory=list)
    prompt: str
    terminal_context: TerminalContext
    task_states: TaskCheckState
    flag: Optional[str] = None
    revision: int
    expires_at: Optional[datetime] = None
    server_time: datetime
    clear_screen: bool = False


class SessionStateResponse(BaseModel):
    """Stateless session state & task progress polling payload."""

    session_id: str
    status: str
    revision: int
    task_states: TaskCheckState
    flag: Optional[str] = None
    expires_at: Optional[datetime] = None
    server_time: datetime


class PcCommandRequest(BaseModel):
    """Restricted Lab PC command request."""

    command: str = Field(..., min_length=1, max_length=256)


class PcCommandResponse(BaseModel):
    """Structured Lab PC command response."""

    node_id: str
    kind: str
    success: bool
    is_real_emulation: bool
    output: str
    clear_screen: bool = False


class SubmitFlagRequest(BaseModel):
    """Flag submission payload."""

    flag: str = Field(..., min_length=1, max_length=256)


class SubmitFlagResponse(BaseModel):
    """Result of validating a submitted session flag."""

    valid: bool
    message: str


class SolutionBlock(BaseModel):
    device: str
    title: str
    explanation: str
    commands: str


class SessionSolutionResponse(BaseModel):
    """Authenticated reference solution blocks (never exposed on public /api/labs)."""

    lab_id: str
    summary: Optional[str] = None
    blocks: list[SolutionBlock] = Field(default_factory=list)


def get_runtime_service(request: Request) -> LabRuntimeService:
    return request.app.state.runtime_service


def get_task_checker(request: Request) -> TaskCheckerService:
    return request.app.state.task_checker


def extract_session_token_from_headers(headers: object) -> Optional[str]:
    """Read capability token from X-Session-Token or Authorization Bearer header."""
    raw = headers.get("x-session-token")  # type: ignore[attr-defined]
    if raw:
        token = str(raw).strip()
        if token:
            return token
    auth = headers.get("authorization")  # type: ignore[attr-defined]
    if auth:
        auth_str = str(auth).strip()
        if auth_str.lower().startswith("bearer "):
            token = auth_str[7:].strip()
            if token:
                return token
    return None


def resolve_session_auth(
    request: Request,
    response: Optional[Response] = None,
    create_if_missing: bool = False,
) -> tuple[str, Optional[str]]:
    """Resolve anonymous owner cookie and optional explicit capability token."""
    owner_id = resolve_anon_owner(
        request, response=response, create_if_missing=create_if_missing
    )
    token = extract_session_token_from_headers(request.headers)
    return owner_id, token


def resolve_anon_owner(
    request: Request,
    response: Optional[Response] = None,
    create_if_missing: bool = False,
) -> str:
    """Read anonymous browser cookie or issue a new one on session creation."""
    existing = request.cookies.get(ANON_COOKIE_NAME)
    if existing:
        return existing

    if create_if_missing and response is not None:
        anon_id = uuid.uuid4().hex
        app_settings = getattr(request.app.state, "settings", None)
        secure = bool(getattr(app_settings, "anon_cookie_secure", False))
        response.set_cookie(
            key=ANON_COOKIE_NAME,
            value=anon_id,
            httponly=True,
            samesite="lax",
            secure=secure,
            path="/",
        )
        return anon_id

    return "__anonymous__"


def _utc_aware(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _validate_switch_terminal_context(
    ctx: TerminalContext, sim_state: LabSimState, node_name: str
) -> None:
    """Reject forged or inconsistent client-supplied TerminalContext."""
    sw = sim_state.switches.get(node_name)
    if sw is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Switch {node_name!r} not found in simulator state",
        )

    if ctx.mode in {"user", "priv", "config"}:
        if ctx.interfaces or ctx.interface_kind is not None or ctx.vlan_id is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid terminal_context for non-submode state",
            )
        return

    if ctx.mode == "config_vlan":
        if ctx.vlan_id is None or not (1 <= ctx.vlan_id <= 4094):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="config_vlan mode requires a valid vlan_id (1-4094)",
            )
        if ctx.vlan_id not in sw.vlans:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Selected VLAN {ctx.vlan_id} does not exist on {node_name}",
            )
        return

    if ctx.mode in {"config_if", "config_if_range"}:
        if not ctx.interfaces or ctx.interface_kind is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"{ctx.mode} requires interfaces and interface_kind",
            )
        if ctx.mode == "config_if_range" and ctx.interface_kind != "physical":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="config_if_range only supports physical interfaces",
            )
        if ctx.mode == "config_if" and len(ctx.interfaces) != 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="config_if requires exactly one interface",
            )
        for iface in ctx.interfaces:
            if ctx.interface_kind == "physical":
                if iface not in sw.interfaces:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Unknown physical interface {iface!r} on {node_name}",
                    )
            elif ctx.interface_kind == "port_channel":
                m = _PO_NAME_RE.match(iface)
                if not m or int(m.group(1)) not in sw.port_channels:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Unknown Port-channel {iface!r} on {node_name}",
                    )
            elif ctx.interface_kind == "svi":
                m = _SVI_NAME_RE.match(iface)
                if not m or int(m.group(1)) not in sw.svis:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Unknown SVI {iface!r} on {node_name}",
                    )


def _to_http_exception(exc: RuntimeErrorBase) -> HTTPException:
    if isinstance(exc, SessionOwnershipError):
        return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    if isinstance(exc, SessionExpiredError):
        return HTTPException(status_code=status.HTTP_410_GONE, detail=str(exc))
    if isinstance(exc, (LabNotFoundError, SessionNotFoundError, NodeNotFoundError)):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, MaxSessionsExceededError):
        return HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)
        )
    if isinstance(exc, (UnresolvedPortMappingError, RuntimeUnavailableError)):
        return HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        )
    if isinstance(exc, AdapterExecutionError):
        return HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)
        )
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)
    )


@router.post("", response_model=SessionSnapshot, status_code=status.HTTP_201_CREATED)
async def create_session(
    payload: CreateSessionRequest,
    request: Request,
    response: Response,
    runtime: LabRuntimeService = Depends(get_runtime_service),
) -> SessionSnapshot:
    owner_id = resolve_anon_owner(request, response, create_if_missing=True)
    try:
        if payload.sandbox is not None:
            return await runtime.create_sandbox_session(
                payload.sandbox, owner_id=owner_id
            )
        assert payload.lab_id is not None
        return await runtime.create_session(payload.lab_id, owner_id=owner_id)
    except RuntimeErrorBase as exc:
        raise _to_http_exception(exc) from exc


@router.get("", response_model=list[SessionSnapshot])
async def list_sessions(
    request: Request,
    runtime: LabRuntimeService = Depends(get_runtime_service),
) -> list[SessionSnapshot]:
    owner_id = resolve_anon_owner(request)
    return await runtime.list_sessions(owner_id=owner_id)


@router.get("/{session_id}", response_model=SessionSnapshot)
async def get_session(
    session_id: str,
    request: Request,
    runtime: LabRuntimeService = Depends(get_runtime_service),
) -> SessionSnapshot:
    owner_id, session_token = resolve_session_auth(request)
    try:
        return await runtime.get_session(
            session_id, owner_id=owner_id, session_token=session_token
        )
    except RuntimeErrorBase as exc:
        raise _to_http_exception(exc) from exc


@router.get("/{session_id}/state", response_model=SessionStateResponse)
async def get_session_state(
    session_id: str,
    request: Request,
    runtime: LabRuntimeService = Depends(get_runtime_service),
    checker: TaskCheckerService = Depends(get_task_checker),
) -> SessionStateResponse:
    """Stateless polling endpoint returning task progress, flag state, revision, and timers."""
    owner_id, session_token = resolve_session_auth(request)
    try:
        record, lab = await runtime.validate_session_access(
            session_id, owner_id=owner_id, session_token=session_token
        )
    except RuntimeErrorBase as exc:
        raise _to_http_exception(exc) from exc

    now_utc = runtime.now()
    if runtime.adapter.provider_name == "simulator":
        if record.sim_state_json is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Simulator state for session {session_id!r} not found",
            )
        sim_state = load_state(record.sim_state_json)
        task_states = checker.evaluate_simulator_state(
            session_id, sim_state, lab, record, now=now_utc
        )
        revision = sim_state.revision
    else:
        task_states = await checker.run_checks(session_id)
        revision = record.version

    return SessionStateResponse(
        session_id=session_id,
        status=record.status,
        revision=revision,
        task_states=task_states,
        flag=task_states.flag,
        expires_at=_utc_aware(record.expires_at),
        server_time=_utc_aware(now_utc) or datetime.now(timezone.utc),
    )


@router.post(
    "/{session_id}/nodes/{node_name}/command",
    response_model=NodeCommandResponse,
)
async def execute_node_command(
    session_id: str,
    node_name: str,
    payload: NodeCommandRequest,
    request: Request,
    runtime: LabRuntimeService = Depends(get_runtime_service),
    checker: TaskCheckerService = Depends(get_task_checker),
) -> NodeCommandResponse:
    """Execute one switch or PC command over stateless HTTPS with CAS concurrency."""
    app_settings = getattr(request.app.state, "settings", None)
    max_len = int(getattr(app_settings, "max_command_length", 512))
    if len(payload.command) > max_len:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Command exceeds maximum length ({max_len} characters).",
        )

    owner_id, session_token = resolve_session_auth(request)
    try:
        record, lab = await runtime.validate_device_operation(
            session_id, node_name, owner_id=owner_id, session_token=session_token
        )
    except RuntimeErrorBase as exc:
        raise _to_http_exception(exc) from exc

    node = next((n for n in lab.nodes if n.name == node_name), None)
    if node is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Node {node_name!r} not found",
        )

    if record.sim_state_json is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Simulator state for session {session_id!r} not found",
        )
    sim_state = load_state(record.sim_state_json)

    now_utc = runtime.now()
    if is_pc_node_type(node.type):
        try:
            pc_res = await runtime.execute_pc_cli(
                session_id,
                node_name,
                payload.command,
                owner_id=owner_id,
                session_token=session_token,
                preloaded_lab=lab,
                preloaded_state=sim_state,
            )
        except OptimisticConcurrencyError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=str(exc)
            ) from exc
        except RuntimeErrorBase as exc:
            raise _to_http_exception(exc) from exc

        latest_record = (
            (runtime.repository.get(session_id) or record)
            if pc_res.qualifying_cross_switch_ping
            else record
        )
        task_states = checker.evaluate_simulator_state(
            session_id, pc_res.updated_state, lab, latest_record, now=now_utc
        )
        out_lines = list(pc_res.output_lines)
        if pc_res.qualifying_cross_switch_ping and task_states.flag:
            vid = pc_res.qualifying_vlan_id or 20
            out_lines.extend(
                [
                    OutputLine(text="", delay_ms=0),
                    OutputLine(
                        text=f"*** Objective reached: cross-switch connectivity in VLAN {vid} ***",
                        delay_ms=0,
                    ),
                    OutputLine(text=f"Flag: {task_states.flag}", delay_ms=0),
                ]
            )

        return NodeCommandResponse(
            output_lines=out_lines,
            prompt=pc_res.prompt,
            terminal_context=TerminalContext(),
            task_states=task_states,
            flag=task_states.flag,
            revision=pc_res.updated_state.revision,
            expires_at=_utc_aware(latest_record.expires_at),
            server_time=_utc_aware(now_utc) or datetime.now(timezone.utc),
            clear_screen=pc_res.clear_screen,
        )

    # Switch node
    _validate_switch_terminal_context(payload.terminal_context, sim_state, node_name)
    try:
        sw_res = await runtime.execute_switch_command(
            session_id,
            node_name,
            payload.terminal_context,
            payload.command,
            owner_id=owner_id,
            session_token=session_token,
            preloaded_lab=lab,
            preloaded_state=sim_state,
        )
    except OptimisticConcurrencyError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    except RuntimeErrorBase as exc:
        raise _to_http_exception(exc) from exc

    out_lines = (
        [OutputLine(text=line, delay_ms=0) for line in sw_res.output.splitlines()]
        if sw_res.output
        else []
    )
    latest_record = record
    task_states = checker.evaluate_simulator_state(
        session_id, sw_res.updated_state, lab, latest_record, now=now_utc
    )
    return NodeCommandResponse(
        output_lines=out_lines,
        prompt=f"{sw_res.prompt} ",
        terminal_context=sw_res.updated_terminal_context,
        task_states=task_states,
        flag=task_states.flag,
        revision=sw_res.updated_state.revision,
        expires_at=_utc_aware(latest_record.expires_at),
        server_time=_utc_aware(now_utc) or datetime.now(timezone.utc),
        clear_screen=False,
    )


@router.post(
    "/{session_id}/nodes/{node_name}/pc-command",
    response_model=PcCommandResponse,
)
async def execute_pc_command(
    session_id: str,
    node_name: str,
    payload: PcCommandRequest,
    request: Request,
    runtime: LabRuntimeService = Depends(get_runtime_service),
) -> PcCommandResponse:
    """Execute a restricted Lab PC command via the explicit command contract."""
    owner_id, session_token = resolve_session_auth(request)
    try:
        result, output = await runtime.execute_pc_command(
            session_id,
            node_name,
            payload.command,
            owner_id=owner_id,
            session_token=session_token,
        )
        return PcCommandResponse(
            node_id=result.node_id,
            kind=result.kind,
            success=result.success,
            is_real_emulation=result.is_real_emulation,
            output=output,
            clear_screen=result.clear_screen,
        )
    except OptimisticConcurrencyError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    except RuntimeErrorBase as exc:
        raise _to_http_exception(exc) from exc


@router.get("/{session_id}/solution", response_model=SessionSolutionResponse)
async def get_session_solution(
    session_id: str,
    request: Request,
    runtime: LabRuntimeService = Depends(get_runtime_service),
) -> SessionSolutionResponse:
    """Return the authenticated lab solution blocks and log the view (no task/flag effect)."""
    owner_id, session_token = resolve_session_auth(request)
    try:
        record, lab = await runtime.validate_session_access(
            session_id, owner_id=owner_id, session_token=session_token
        )
    except RuntimeErrorBase as exc:
        raise _to_http_exception(exc) from exc

    if record.status in {"expired", "stopping", "stopped"}:
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail=f"Session {session_id!r} has expired",
        )

    logging.getLogger("netlab.http").info(
        "Solution viewed for session %s (lab %s)",
        session_id,
        lab.metadata.id,
        extra={"session_id": session_id, "lab_id": lab.metadata.id},
    )

    if lab.solution is None:
        return SessionSolutionResponse(lab_id=lab.metadata.id, summary=None, blocks=[])

    blocks: list[SolutionBlock] = []
    for device, raw_cmds in lab.solution.configs.items():
        node_info = next((n for n in lab.nodes if n.name == device), None)
        title = f"{device} ({node_info.role})" if node_info and node_info.role else device
        explanation = lab.solution.explanations.get(
            device, f"Configuration and verification commands for {device}."
        )
        blocks.append(
            SolutionBlock(
                device=device,
                title=title,
                explanation=explanation,
                commands=raw_cmds.strip(),
            )
        )
    if lab.solution.verification:
        blocks.append(
            SolutionBlock(
                device="Verification",
                title="Verification Commands",
                explanation=lab.solution.verification_explanation
                or "Run verification commands on PC7 and switches after applying the steps above.",
                commands=lab.solution.verification.strip(),
            )
        )

    return SessionSolutionResponse(
        lab_id=lab.metadata.id,
        summary=lab.solution.summary,
        blocks=blocks,
    )


@router.get("/{session_id}/tasks", response_model=TaskCheckState)
async def get_session_tasks(
    session_id: str,
    request: Request,
    refresh: bool = Query(default=False),
    checker: TaskCheckerService = Depends(get_task_checker),
) -> TaskCheckState:
    owner_id, session_token = resolve_session_auth(request)
    try:
        if refresh:
            await checker.get_state(
                session_id, owner_id=owner_id, session_token=session_token
            )
            return await checker.run_checks(session_id)
        return await checker.get_state(
            session_id, owner_id=owner_id, session_token=session_token
        )
    except RuntimeErrorBase as exc:
        raise _to_http_exception(exc) from exc


@router.post("/{session_id}/flag", response_model=SubmitFlagResponse)
async def submit_session_flag(
    session_id: str,
    payload: SubmitFlagRequest,
    request: Request,
    checker: TaskCheckerService = Depends(get_task_checker),
) -> SubmitFlagResponse:
    owner_id, session_token = resolve_session_auth(request)
    try:
        valid, message = await checker.verify_submitted_flag(
            session_id,
            payload.flag,
            owner_id=owner_id,
            session_token=session_token,
        )
        return SubmitFlagResponse(valid=valid, message=message)
    except RuntimeErrorBase as exc:
        raise _to_http_exception(exc) from exc


@router.post("/{session_id}/reset", response_model=SessionSnapshot)
async def reset_session(
    session_id: str,
    request: Request,
    runtime: LabRuntimeService = Depends(get_runtime_service),
    checker: TaskCheckerService = Depends(get_task_checker),
) -> SessionSnapshot:
    owner_id, session_token = resolve_session_auth(request)
    try:
        snapshot = await runtime.reset_session(
            session_id, owner_id=owner_id, session_token=session_token
        )
        await checker.reset_session(session_id)
        return snapshot
    except OptimisticConcurrencyError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    except RuntimeErrorBase as exc:
        raise _to_http_exception(exc) from exc


@router.delete("/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def stop_session(
    session_id: str,
    request: Request,
    runtime: LabRuntimeService = Depends(get_runtime_service),
    checker: TaskCheckerService = Depends(get_task_checker),
) -> None:
    owner_id, session_token = resolve_session_auth(request)
    try:
        await runtime.stop_session(
            session_id, owner_id=owner_id, session_token=session_token
        )
        await checker.cleanup_session(session_id)
    except RuntimeErrorBase as exc:
        raise _to_http_exception(exc) from exc
