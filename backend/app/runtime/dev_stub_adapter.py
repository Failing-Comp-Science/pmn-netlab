from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Optional

from app.runtime.base import (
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
    SessionNotFoundError,
)
from app.schemas.lab import LabDefinition, is_pc_node_type
from app.services.pc_commands import PcEndpointOperation, PcOperationResult


@dataclass
class _DevStubNode:
    name: str
    node_type: str
    ip_address: Optional[str] = None
    netmask: Optional[str] = None
    gateway: Optional[str] = None
    mac_address: str = "02:00:00:00:00:00"
    interface_name: str = "nic0"


@dataclass
class _DevStubSession:
    session_id: str
    lab: LabDefinition
    runtime_reference: str
    nodes: dict[str, _DevStubNode] = field(default_factory=dict)


def _deterministic_mac(session_id: str, node_name: str) -> str:
    digest = hashlib.sha256(f"{session_id}:{node_name}".encode("utf-8")).digest()
    return f"02:{digest[0]:02x}:{digest[1]:02x}:{digest[2]:02x}:{digest[3]:02x}:{digest[4]:02x}"


class DevStubRuntimeAdapter(NetworkRuntimeProvider):
    """
    Development/test-only non-emulating runtime adapter.

    - Explicitly reports `is_real_emulation = False`.
    - Does NOT pretend to execute Cisco IOS commands.
    - Does NOT fabricate ICMP ping responses or network convergence.
    - Rejected at startup if NETLAB_ENVIRONMENT=production.
    """

    provider_name = "dev_stub"
    is_real_emulation = False

    def __init__(self) -> None:
        self._sessions: dict[str, _DevStubSession] = {}
        self._destroyed_refs: set[str] = set()

    async def check_host_readiness(self) -> ReadinessReport:
        return ReadinessReport(
            provider=self.provider_name,
            ready=True,
            is_real_emulation=False,
            missing_prerequisites=[
                "Real Cisco virtual switch runtime (CML or GNS3) is not configured"
            ],
            details="Development/test-only stub active; no real packet emulation.",
        )

    async def validate_appliances(
        self, spec: LabDefinition
    ) -> ApplianceValidationReport:
        unresolved = spec.unresolved_runtime_ports()
        return ApplianceValidationReport(
            provider=self.provider_name,
            valid=True,
            unresolved_ports=unresolved,
            missing_appliances=["Real Cisco IOSvL2/IOL-L2 appliance not connected in dev_stub"],
            details="dev_stub accepts unmapped logical ports for UI/lifecycle development only.",
        )

    async def provision_session(
        self, spec: ProvisionSessionSpec
    ) -> RuntimeProvisionResult:
        stub_nodes: dict[str, _DevStubNode] = {}
        runtime_nodes: dict[str, NodeRuntimeInfo] = {}

        for idx, node in enumerate(spec.lab.nodes):
            ip_addr = node.addressing.ip if node.addressing else None
            netmask = node.addressing.netmask() if node.addressing else None
            gateway = node.addressing.gateway if node.addressing else None
            stub_nodes[node.name] = _DevStubNode(
                name=node.name,
                node_type=node.type,
                ip_address=ip_addr,
                netmask=netmask,
                gateway=gateway,
                mac_address=_deterministic_mac(spec.session_id, node.name),
                interface_name=node.logical_ports[0] if node.logical_ports else "nic0",
            )
            endpoint = ConsoleEndpoint(
                node_name=node.name,
                transport="dev_stub",
                host="127.0.0.1",
                port=5000 + idx,
                status="running",
                is_real_emulation=False,
            )
            runtime_nodes[node.name] = NodeRuntimeInfo(
                name=node.name,
                type=node.type,
                status="running",
                console=endpoint,
            )

        runtime_ref = f"devstub-{spec.session_id}"
        self._destroyed_refs.discard(runtime_ref)
        self._sessions[spec.session_id] = _DevStubSession(
            session_id=spec.session_id,
            lab=spec.lab,
            runtime_reference=runtime_ref,
            nodes=stub_nodes,
        )
        return RuntimeProvisionResult(
            session_id=spec.session_id,
            lab_id=spec.lab.metadata.id,
            provider=self.provider_name,
            runtime_reference=runtime_ref,
            is_real_emulation=False,
            nodes=runtime_nodes,
        )

    async def inspect_session(
        self, runtime_reference: str
    ) -> RuntimeInspectionResult:
        sess = next(
            (s for s in self._sessions.values() if s.runtime_reference == runtime_reference),
            None,
        )
        if sess is None:
            return RuntimeInspectionResult(
                runtime_reference=runtime_reference,
                provider=self.provider_name,
                exists=False,
                all_nodes_ready=False,
                details="Session not found in dev_stub.",
            )
        nodes = {
            name: NodeRuntimeInfo(
                name=name,
                type=node.node_type,
                status="running",
                console=ConsoleEndpoint(
                    node_name=name,
                    transport="dev_stub",
                    host="127.0.0.1",
                    port=5000,
                    status="running",
                    is_real_emulation=False,
                ),
            )
            for name, node in sess.nodes.items()
        }
        return RuntimeInspectionResult(
            runtime_reference=runtime_reference,
            provider=self.provider_name,
            exists=True,
            all_nodes_ready=True,
            nodes=nodes,
            details="dev_stub (not real emulation).",
        )

    async def open_device_console(
        self, session_id: str, node_id: str
    ) -> ConsoleEndpoint:
        sess = self._sessions.get(session_id)
        if sess is None:
            raise SessionNotFoundError(f"Session {session_id!r} not found")
        if node_id not in sess.nodes:
            raise NodeNotFoundError(
                f"Node {node_id!r} not found in session {session_id!r}"
            )
        idx = list(sess.nodes.keys()).index(node_id)
        return ConsoleEndpoint(
            node_name=node_id,
            transport="dev_stub",
            host="127.0.0.1",
            port=5000 + idx,
            status="running",
            is_real_emulation=False,
        )

    async def execute_pc_operation(
        self,
        session_id: str,
        node_id: str,
        operation: PcEndpointOperation,
    ) -> PcOperationResult:
        sess = self._sessions.get(session_id)
        if sess is None:
            raise SessionNotFoundError(f"Session {session_id!r} not found")
        node = sess.nodes.get(node_id)
        if node is None:
            raise NodeNotFoundError(
                f"Node {node_id!r} not found in session {session_id!r}"
            )
        if not is_pc_node_type(node.node_type):
            return PcOperationResult(
                node_id=node_id,
                kind=operation.kind,
                success=False,
                is_real_emulation=False,
                error=f"{node_id} is not a Lab PC endpoint.",
            )

        if operation.kind == "clear":
            return PcOperationResult(
                node_id=node_id,
                kind="clear",
                success=True,
                is_real_emulation=False,
                clear_screen=True,
            )

        if operation.kind == "help":
            return PcOperationResult(
                node_id=node_id,
                kind="help",
                success=True,
                is_real_emulation=False,
            )

        if operation.kind == "unsupported":
            return PcOperationResult(
                node_id=node_id,
                kind="unsupported",
                success=False,
                is_real_emulation=False,
                error=operation.parse_error or "Unsupported command.",
            )

        if operation.kind == "ping":
            # NEVER fabricate ping success in dev_stub!
            return PcOperationResult(
                node_id=node_id,
                kind="ping",
                success=False,
                is_real_emulation=False,
                error=(
                    f"[DevStub] Cannot ping {operation.target_ip}: dev_stub is not real "
                    "network emulation and never fabricates ICMP packets."
                ),
            )

        if operation.kind == "refresh":
            lab_node = next(
                (n for n in sess.lab.nodes if n.name == node_id),
                None,
            )
            if lab_node and lab_node.addressing:
                node.ip_address = lab_node.addressing.ip
                node.netmask = lab_node.addressing.netmask()
                node.gateway = lab_node.addressing.gateway
            return PcOperationResult(
                node_id=node_id,
                kind="refresh",
                success=True,
                is_real_emulation=False,
                ip_address=node.ip_address,
                netmask=node.netmask,
                gateway=node.gateway,
                note="dev_stub state refreshed from static spec (not real emulation)",
            )

        if operation.kind == "ipconfig_renew":
            return PcOperationResult(
                node_id=node_id,
                kind="ipconfig_renew",
                success=True,
                is_real_emulation=False,
                ip_address=node.ip_address,
                netmask=node.netmask,
                gateway=node.gateway,
                addressing_mode="Static",
            )

        if operation.kind == "arp":
            return PcOperationResult(
                node_id=node_id,
                kind="arp",
                success=True,
                is_real_emulation=False,
                ip_address=node.ip_address,
                arp_entries=[],
                note="No ARP entries (dev_stub does not emulate L2 frames).",
            )

        if operation.kind == "route_print":
            routes: list[dict[str, str]] = []
            if node.ip_address and node.netmask and node.gateway:
                routes.append(
                    {
                        "destination": "0.0.0.0",
                        "netmask": "0.0.0.0",
                        "gateway": node.gateway,
                        "interface": node.interface_name,
                    }
                )
            return PcOperationResult(
                node_id=node_id,
                kind="route_print",
                success=True,
                is_real_emulation=False,
                routes=routes,
                note="Configured static default route (dev_stub — not real emulation).",
            )

        # ipconfig / ipconfig_all / ifconfig
        return PcOperationResult(
            node_id=node_id,
            kind=operation.kind,
            success=True,
            is_real_emulation=False,
            ip_address=node.ip_address,
            netmask=node.netmask,
            gateway=node.gateway,
            interface_name=node.interface_name,
            mac_address=node.mac_address,
            link_up=None,
            addressing_mode="Static",
            note="dev_stub (not real emulation)",
        )

    async def reset_session(
        self, session_id: str, spec: ProvisionSessionSpec
    ) -> RuntimeProvisionResult:
        if session_id not in self._sessions:
            raise SessionNotFoundError(f"Session {session_id!r} not found")
        return await self.provision_session(spec)

    async def destroy_session(
        self, session_id: str, runtime_reference: Optional[str]
    ) -> CleanupResult:
        sess = self._sessions.pop(session_id, None)
        ref = runtime_reference or (sess.runtime_reference if sess else f"devstub-{session_id}")
        self._destroyed_refs.add(ref)
        return CleanupResult(
            runtime_reference=ref,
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
