from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

import yaml

from app.runtime.base import (
    AdapterExecutionError,
    ApplianceValidationReport,
    CleanupInspectionResult,
    CleanupResult,
    ConsoleEndpoint,
    NetworkRuntimeProvider,
    NodeNotFoundError,
    NodeRuntimeInfo,
    ProvisionSessionSpec,
    ReadinessReport,
    RuntimeInspectionResult,
    RuntimeProvisionResult,
    RuntimeUnavailableError,
    SessionNotFoundError,
    UnresolvedPortMappingError,
)
from app.schemas.lab import LabDefinition, is_switch_node_type
from app.services.pc_commands import PcEndpointOperation, PcOperationResult

_CONTAINERLAB_KIND_MAP: dict[str, str] = {
    "iosvl2": "cisco_iosvl2",
    "cisco_switch": "cisco_iosvl2",
    "switch": "cisco_iosvl2",
    "iosv": "cisco_iosv",
    "router": "cisco_iosv",
    "firewall": "linux",
    "lab_pc": "linux",
    "vpcs": "linux",
    "server": "linux",
}

_CONSOLE_PORT_MAP: dict[str, int] = {
    "iosvl2": 5000,
    "cisco_switch": 5000,
    "switch": 5000,
    "iosv": 5000,
    "router": 5000,
    "firewall": 22,
    "lab_pc": 22,
    "vpcs": 5000,
    "server": 22,
}

CommandRunner = Callable[[list[str], Path], Awaitable[tuple[int, str, str]]]


async def default_subprocess_runner(
    args: list[str], cwd: Path
) -> tuple[int, str, str]:
    """Execute a containerlab CLI command via asyncio subprocess."""
    proc = await asyncio.create_subprocess_exec(
        *args,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout_b, stderr_b = await proc.communicate()
    return (
        proc.returncode if proc.returncode is not None else 1,
        stdout_b.decode("utf-8", errors="replace"),
        stderr_b.decode("utf-8", errors="replace"),
    )


class ContainerlabAdapter(NetworkRuntimeProvider):
    """Runtime adapter orchestrating isolated per-session topologies with containerlab."""

    provider_name = "containerlab"
    is_real_emulation = True

    def __init__(
        self,
        workdir: Path,
        containerlab_bin: str = "containerlab",
        runner: Optional[CommandRunner] = None,
        switch_cpu_limit: float = 1.0,
        switch_memory_limit: str = "1024m",
        host_cpu_limit: float = 0.25,
        host_memory_limit: str = "128m",
    ) -> None:
        self._workdir = workdir
        self._containerlab_bin = containerlab_bin
        self._runner = runner or default_subprocess_runner
        self._switch_cpu_limit = switch_cpu_limit
        self._switch_memory_limit = switch_memory_limit
        self._host_cpu_limit = host_cpu_limit
        self._host_memory_limit = host_memory_limit
        self._sessions: dict[str, RuntimeProvisionResult] = {}
        self._session_subnets: dict[str, int] = {}

    async def check_host_readiness(self) -> ReadinessReport:
        clab_path = shutil.which(self._containerlab_bin)
        missing: list[str] = []
        if not clab_path:
            missing.append(f"'{self._containerlab_bin}' CLI binary not found in PATH")
        if not Path("/dev/kvm").exists():
            missing.append("Linux KVM (/dev/kvm) unavailable for Cisco virtual switch QEMU appliances")
        return ReadinessReport(
            provider=self.provider_name,
            ready=len(missing) == 0,
            is_real_emulation=True,
            missing_prerequisites=missing,
        )

    async def validate_appliances(
        self, spec: LabDefinition
    ) -> ApplianceValidationReport:
        unresolved = spec.unresolved_runtime_ports()
        readiness = await self.check_host_readiness()
        return ApplianceValidationReport(
            provider=self.provider_name,
            valid=readiness.ready and len(unresolved) == 0,
            unresolved_ports=unresolved,
            missing_appliances=readiness.missing_prerequisites,
        )

    async def provision_session(
        self, spec: ProvisionSessionSpec
    ) -> RuntimeProvisionResult:
        unresolved = spec.lab.unresolved_runtime_ports()
        if unresolved:
            raise UnresolvedPortMappingError(
                "Cannot provision containerlab topology with unresolved runtime port mappings: "
                + ", ".join(unresolved)
            )

        session_id = spec.session_id
        lab = spec.lab
        session_dir = self._session_dir(session_id)
        configs_dir = session_dir / "configs"
        configs_dir.mkdir(parents=True, exist_ok=True)

        topo_path = session_dir / "topology.clab.yml"
        clab_topology = self._build_clab_topology(session_id, lab, configs_dir)
        topo_path.write_text(
            yaml.safe_dump(clab_topology, sort_keys=False), encoding="utf-8"
        )

        rc, _stdout, stderr = await self._runner(
            [self._containerlab_bin, "deploy", "-t", str(topo_path), "--reconfigure"],
            session_dir,
        )
        if rc != 0:
            raise AdapterExecutionError(
                f"containerlab deploy failed for session {session_id}: {stderr.strip()}"
            )

        inspect_map = await self._inspect_containers(session_dir, topo_path)
        nodes_info: dict[str, NodeRuntimeInfo] = {}
        for node in lab.nodes:
            container = inspect_map.get(node.name, {})
            host = (
                container.get("ipv4_address", "").split("/")[0]
                or "127.0.0.1"
            )
            port = _CONSOLE_PORT_MAP.get(node.type, 5000)
            transport = "telnet" if port == 5000 else "tcp"
            endpoint = ConsoleEndpoint(
                node_name=node.name,
                transport=transport,
                host=host,
                port=port,
                status="running",
                is_real_emulation=True,
            )
            nodes_info[node.name] = NodeRuntimeInfo(
                name=node.name,
                type=node.type,
                status="running",
                console=endpoint,
            )

        result = RuntimeProvisionResult(
            session_id=session_id,
            lab_id=lab.metadata.id,
            provider=self.provider_name,
            runtime_reference=f"netlab-{session_id[:12]}",
            is_real_emulation=True,
            nodes=nodes_info,
            workdir=str(session_dir),
        )
        self._sessions[session_id] = result
        return result

    async def inspect_session(
        self, runtime_reference: str
    ) -> RuntimeInspectionResult:
        sess = next(
            (s for s in self._sessions.values() if s.runtime_reference == runtime_reference),
            None,
        )
        return RuntimeInspectionResult(
            runtime_reference=runtime_reference,
            provider=self.provider_name,
            exists=sess is not None,
            all_nodes_ready=sess is not None,
            nodes=sess.nodes if sess else {},
        )

    async def open_device_console(
        self, session_id: str, node_id: str
    ) -> ConsoleEndpoint:
        session = self._sessions.get(session_id)
        if session is None:
            raise SessionNotFoundError(f"Session {session_id!r} not found")
        node_info = session.nodes.get(node_id)
        if node_info is None:
            raise NodeNotFoundError(
                f"Node {node_id!r} not found in session {session_id!r}"
            )
        return node_info.console

    async def execute_pc_operation(
        self,
        session_id: str,
        node_id: str,
        operation: PcEndpointOperation,
    ) -> PcOperationResult:
        raise RuntimeUnavailableError(
            "Isolated Lab PC container namespace command execution is scheduled for Milestone 3."
        )

    async def reset_session(
        self, session_id: str, spec: ProvisionSessionSpec
    ) -> RuntimeProvisionResult:
        await self.destroy_session(session_id, f"netlab-{session_id[:12]}")
        return await self.provision_session(spec)

    async def destroy_session(
        self, session_id: str, runtime_reference: Optional[str]
    ) -> CleanupResult:
        session_dir = self._session_dir(session_id)
        topo_path = session_dir / "topology.clab.yml"
        if topo_path.is_file():
            rc, _stdout, stderr = await self._runner(
                [self._containerlab_bin, "destroy", "-t", str(topo_path), "--cleanup"],
                session_dir,
            )
            if rc != 0:
                raise AdapterExecutionError(
                    f"containerlab destroy failed for session {session_id}: {stderr.strip()}"
                )
        shutil.rmtree(session_dir, ignore_errors=True)
        self._sessions.pop(session_id, None)
        self._session_subnets.pop(session_id, None)
        return CleanupResult(
            runtime_reference=runtime_reference or f"netlab-{session_id[:12]}",
            provider=self.provider_name,
            destroyed=True,
        )

    async def inspect_cleanup(
        self, runtime_reference: str
    ) -> CleanupInspectionResult:
        remaining = [
            s.session_id
            for s in self._sessions.values()
            if s.runtime_reference == runtime_reference
        ]
        return CleanupInspectionResult(
            runtime_reference=runtime_reference,
            provider=self.provider_name,
            clean=len(remaining) == 0,
            remaining_resources=remaining,
        )

    def _allocate_subnet_octet(self, session_id: str) -> int:
        if session_id in self._session_subnets:
            return self._session_subnets[session_id]
        used = set(self._session_subnets.values())
        for octet in range(1, 250):
            if octet not in used:
                self._session_subnets[session_id] = octet
                return octet
        raise AdapterExecutionError("No isolated management subnets available")

    def _session_dir(self, session_id: str) -> Path:
        safe_id = "".join(ch for ch in session_id if ch.isalnum() or ch in "-_")
        return self._workdir / safe_id

    def _build_clab_topology(
        self, session_id: str, lab: LabDefinition, configs_dir: Path
    ) -> dict[str, Any]:
        short_id = session_id[:12]
        subnet_octet = self._allocate_subnet_octet(session_id)
        nodes_cfg: dict[str, dict[str, Any]] = {}

        for node in lab.nodes:
            is_appliance = is_switch_node_type(node.type) or node.type in {
                "iosv",
                "router",
                "firewall",
            }
            node_spec: dict[str, Any] = {
                "kind": _CONTAINERLAB_KIND_MAP.get(node.type, "linux"),
                "image": node.image,
                "cpu": (
                    self._switch_cpu_limit if is_appliance else self._host_cpu_limit
                ),
                "memory": (
                    self._switch_memory_limit
                    if is_appliance
                    else self._host_memory_limit
                ),
            }
            bootstrap = (
                lab.bootstrap_configs.get(node.name)
                or lab.startup_configs.get(node.name)
                or ""
            ).strip()
            if bootstrap:
                cfg_file = configs_dir / f"{node.name}.cfg"
                cfg_file.write_text(bootstrap + "\n", encoding="utf-8")
                node_spec["startup-config"] = str(cfg_file)
            nodes_cfg[node.name] = node_spec

        clab_links: list[dict[str, list[str]]] = []
        for link in lab.links:
            ep_a, ep_b = link.endpoints
            assert ep_a.port is not None and ep_b.port is not None
            phys_a = lab.runtime_port_mappings[ep_a.node][ep_a.port]
            phys_b = lab.runtime_port_mappings[ep_b.node][ep_b.port]
            clab_links.append(
                {"endpoints": [f"{ep_a.node}:{phys_a}", f"{ep_b.node}:{phys_b}"]}
            )

        return {
            "name": f"netlab-{short_id}",
            "mgmt": {
                "network": f"netlab-mgmt-{short_id}",
                "ipv4-subnet": f"172.30.{subnet_octet}.0/24",
                "external-access": False,
            },
            "topology": {
                "nodes": nodes_cfg,
                "links": clab_links,
            },
        }

    async def _inspect_containers(
        self, session_dir: Path, topo_path: Path
    ) -> dict[str, dict[str, Any]]:
        rc, stdout, stderr = await self._runner(
            [self._containerlab_bin, "inspect", "-t", str(topo_path), "--format", "json"],
            session_dir,
        )
        if rc != 0:
            raise AdapterExecutionError(
                f"containerlab inspect failed: {stderr.strip()}"
            )
        if not stdout.strip():
            return {}
        payload = json.loads(stdout)
        containers = payload.get("containers", [])
        result: dict[str, dict[str, Any]] = {}
        for item in containers:
            name = item.get("name", "")
            node_name = name.split("-")[-1] if "-" in name else name
            if node_name:
                result[node_name] = item
        return result
