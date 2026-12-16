from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
from abc import ABC, abstractmethod
from typing import Callable, Optional

from app.services.pc_commands import PcEndpointOperation, PcOperationResult


class PcEndpointTransport(ABC):
    """Abstraction for executing structured operations inside an isolated Lab PC."""

    @abstractmethod
    async def execute(
        self,
        target_ref: str,
        operation: PcEndpointOperation,
        *,
        timeout_seconds: Optional[float] = None,
    ) -> PcOperationResult:
        """Execute operation inside endpoint `target_ref` and return structured result."""

    @abstractmethod
    async def cancel(self, operation_id: str) -> bool:
        """Cancel an in-flight operation and terminate its endpoint child process."""


class SubprocessEndpointTransport(PcEndpointTransport):
    """
    Executes `netlab-pc-ctl exec` inside an endpoint via an argument-array command builder
    (e.g., `docker exec -i <container> netlab-pc-ctl exec` or `ip netns exec ...`).

    Never uses `shell=True`. Kills the spawned process group on timeout or cancellation.
    """

    def __init__(
        self,
        command_builder: Callable[[str], list[str]],
    ) -> None:
        self._command_builder = command_builder
        self._active_procs: dict[str, asyncio.subprocess.Process] = {}

    async def execute(
        self,
        target_ref: str,
        operation: PcEndpointOperation,
        *,
        timeout_seconds: Optional[float] = None,
    ) -> PcOperationResult:
        cmd = self._command_builder(target_ref)
        effective_timeout = timeout_seconds or (operation.timeout_seconds + 2.0)
        payload = operation.model_dump_json().encode("utf-8")

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )

        op_id = operation.operation_id
        if op_id:
            self._active_procs[op_id] = proc

        try:
            stdout_b, stderr_b = await asyncio.wait_for(
                proc.communicate(input=payload),
                timeout=effective_timeout,
            )
        except asyncio.TimeoutError:
            self._kill_process_group(proc.pid)
            with contextlib.suppress(Exception):
                await proc.communicate()
            return PcOperationResult(
                node_id=target_ref,
                kind=operation.kind,
                success=False,
                is_real_emulation=True,
                error_code="TIMEOUT",
                error=f"Endpoint operation timed out after {effective_timeout}s; process terminated.",
            )
        except asyncio.CancelledError:
            self._kill_process_group(proc.pid)
            with contextlib.suppress(Exception):
                await proc.communicate()
            raise
        finally:
            if op_id:
                self._active_procs.pop(op_id, None)

        stdout_txt = stdout_b.decode("utf-8", errors="replace").strip()
        stderr_txt = stderr_b.decode("utf-8", errors="replace").strip()
        if not stdout_txt:
            return PcOperationResult(
                node_id=target_ref,
                kind=operation.kind,
                success=False,
                is_real_emulation=True,
                error_code="TRANSPORT_ERROR",
                error=stderr_txt or f"Endpoint process exited with code {proc.returncode}",
            )

        try:
            data = json.loads(stdout_txt)
        except json.JSONDecodeError as exc:
            return PcOperationResult(
                node_id=target_ref,
                kind=operation.kind,
                success=False,
                is_real_emulation=True,
                error_code="INVALID_AGENT_OUTPUT",
                error=f"Malformed agent output: {exc}",
            )

        return PcOperationResult.model_validate(data)

    async def cancel(self, operation_id: str) -> bool:
        proc = self._active_procs.get(operation_id)
        if proc is None or proc.returncode is not None:
            return False
        self._kill_process_group(proc.pid)
        with contextlib.suppress(Exception):
            await proc.wait()
        return True

    @staticmethod
    def _kill_process_group(pid: int) -> None:
        try:
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except PermissionError:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
