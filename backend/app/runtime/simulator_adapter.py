"""Fixed educational simulator runtime adapter.

This adapter is explicitly a purpose-built simulator (`is_real_emulation = False`).
It never executes real Cisco IOS images, never runs Windows VMs, and never
claims real ICMP packet transmission. All switch and PC state lives in
serializable `LabSimState` persisted through `SessionRepository` using
optimistic CAS (`get_state` / `save_state_if_revision`).
"""

from __future__ import annotations

import ipaddress
from typing import Optional

from app.db.repository import OptimisticConcurrencyError, SessionRepository
from app.perf import measure_engine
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
from app.schemas.lab import LabDefinition
from app.services.pc_commands import PcEndpointOperation, PcOperationResult, PingStats
from app.simulation.derive import derive_operational_state
from app.simulation.pc_cli import PcCommandResult, execute_pc_command as run_pc_cli
from app.simulation.reachability import (
    can_reach,
    deterministic_rtt_ms,
    failure_text_for_reason,
    pc_mac,
)
from app.simulation.state import (
    PC_TABLE,
    LabSimState,
    TerminalContext,
    dump_state,
    initial_lab_state,
    load_state,
)
from app.simulation.switch_cli import (
    SwitchCommandResult,
    execute_switch_command as run_switch_cli,
)


class SimulatorRuntimeAdapter(NetworkRuntimeProvider):
    """Runtime adapter backed by the pure deterministic LabSimState engine."""

    provider_name = "simulator"
    is_real_emulation = False

    def __init__(self, repository: Optional[SessionRepository] = None) -> None:
        self._repo = repository
        self._memory_states: dict[str, str] = {}

    def _load_sim_state(self, session_id: str) -> Optional[LabSimState]:
        if self._repo is not None:
            return self._repo.get_state(session_id)
        payload = self._memory_states.get(session_id)
        if payload is None:
            return None
        return load_state(payload)

    def _save_initial_state(self, session_id: str, state: LabSimState) -> None:
        if self._repo is not None:
            self._repo.save_sim_state_json(session_id, dump_state(state))
            return
        self._memory_states[session_id] = dump_state(state)

    def _save_state_if_revision(
        self, session_id: str, new_state: LabSimState, expected_revision: int
    ) -> bool:
        if self._repo is not None:
            return self._repo.save_state_if_revision(
                session_id, new_state, expected_revision
            )

        cur_raw = self._memory_states.get(session_id)
        if cur_raw is None:
            return False
        cur = load_state(cur_raw)
        if cur.revision != expected_revision:
            return False
        to_store = (
            new_state
            if new_state.revision == expected_revision + 1
            else new_state.model_copy(update={"revision": expected_revision + 1})
        )
        self._memory_states[session_id] = dump_state(to_store)
        return True

    async def check_host_readiness(self) -> ReadinessReport:
        return ReadinessReport(
            provider=self.provider_name,
            ready=True,
            is_real_emulation=False,
            missing_prerequisites=[],
            details="Simulated networking lab active (deterministic educational simulator).",
        )

    async def validate_appliances(
        self, spec: LabDefinition
    ) -> ApplianceValidationReport:
        return ApplianceValidationReport(
            provider=self.provider_name,
            valid=True,
            unresolved_ports=[],
            missing_appliances=[],
            details="Simulated networking lab uses fixed virtual port map (no external appliance needed).",
        )

    async def provision_session(
        self, spec: ProvisionSessionSpec
    ) -> RuntimeProvisionResult:
        state = initial_lab_state()
        self._save_initial_state(spec.session_id, state)

        runtime_nodes: dict[str, NodeRuntimeInfo] = {}
        for node in spec.lab.nodes:
            runtime_nodes[node.name] = NodeRuntimeInfo(
                name=node.name,
                type=node.type,
                status="running",
                console=ConsoleEndpoint(
                    node_name=node.name,
                    transport="simulator",
                    host="127.0.0.1",
                    port=0,
                    status="running",
                    is_real_emulation=False,
                ),
            )

        return RuntimeProvisionResult(
            session_id=spec.session_id,
            lab_id=spec.lab.metadata.id,
            provider=self.provider_name,
            runtime_reference=f"sim-{spec.session_id}",
            is_real_emulation=False,
            nodes=runtime_nodes,
        )

    async def inspect_session(
        self, runtime_reference: str
    ) -> RuntimeInspectionResult:
        session_id = runtime_reference.removeprefix("sim-")
        state = self._load_sim_state(session_id)
        if state is None:
            return RuntimeInspectionResult(
                runtime_reference=runtime_reference,
                provider=self.provider_name,
                exists=False,
                all_nodes_ready=False,
                details="Simulated session state not found.",
            )

        nodes: dict[str, NodeRuntimeInfo] = {}
        for name in list(state.switches.keys()) + list(state.pcs.keys()):
            node_type = "cisco_switch" if name in state.switches else "lab_pc"
            nodes[name] = NodeRuntimeInfo(
                name=name,
                type=node_type,
                status="running",
                console=ConsoleEndpoint(
                    node_name=name,
                    transport="simulator",
                    host="127.0.0.1",
                    port=0,
                    status="running",
                    is_real_emulation=False,
                ),
            )
        return RuntimeInspectionResult(
            runtime_reference=runtime_reference,
            provider=self.provider_name,
            exists=True,
            all_nodes_ready=True,
            nodes=nodes,
            details="Simulated networking lab (not real hardware/IOS emulation).",
        )

    async def open_device_console(
        self, session_id: str, node_id: str
    ) -> ConsoleEndpoint:
        state = self._load_sim_state(session_id)
        if state is None:
            raise SessionNotFoundError(f"Session {session_id!r} not found")
        if node_id not in state.switches and node_id not in state.pcs:
            raise NodeNotFoundError(
                f"Node {node_id!r} not found in session {session_id!r}"
            )
        return ConsoleEndpoint(
            node_name=node_id,
            transport="simulator",
            host="127.0.0.1",
            port=0,
            status="running",
            is_real_emulation=False,
        )

    async def execute_switch_command(
        self,
        session_id: str,
        node_id: str,
        terminal_context: TerminalContext,
        command: str,
        preloaded_state: Optional[LabSimState] = None,
    ) -> SwitchCommandResult:
        for attempt in range(2):
            state = (
                preloaded_state
                if (attempt == 0 and preloaded_state is not None)
                else self._load_sim_state(session_id)
            )
            if state is None:
                raise SessionNotFoundError(f"Session {session_id!r} not found")
            if node_id not in state.switches:
                raise NodeNotFoundError(
                    f"Switch node {node_id!r} not found in session {session_id!r}"
                )

            with measure_engine():
                result = run_switch_cli(state, node_id, terminal_context, command)
            if not result.configuration_changed and result.updated_state.revision == state.revision:
                return result

            if self._save_state_if_revision(
                session_id, result.updated_state, state.revision
            ):
                return result
            if attempt == 1:
                raise OptimisticConcurrencyError(
                    "Concurrent state modification conflict; please retry command."
                )

        raise OptimisticConcurrencyError("Concurrent state modification conflict.")

    async def execute_pc_cli(
        self,
        session_id: str,
        node_id: str,
        raw_command: str,
        preloaded_state: Optional[LabSimState] = None,
    ) -> PcCommandResult:
        """Execute a cmd-style simulated PC command with CAS conflict retry."""
        for attempt in range(2):
            state = (
                preloaded_state
                if (attempt == 0 and preloaded_state is not None)
                else self._load_sim_state(session_id)
            )
            if state is None:
                raise SessionNotFoundError(f"Session {session_id!r} not found")
            if node_id not in state.pcs:
                raise NodeNotFoundError(
                    f"PC node {node_id!r} not found in session {session_id!r}"
                )

            with measure_engine():
                result = run_pc_cli(state, node_id, raw_command)
            if not result.state_changed and result.updated_state.revision == state.revision:
                return result

            if self._save_state_if_revision(
                session_id, result.updated_state, state.revision
            ):
                return result
            if attempt == 1:
                raise OptimisticConcurrencyError(
                    "Concurrent state modification conflict; please retry command."
                )

        raise OptimisticConcurrencyError("Concurrent state modification conflict.")

    async def execute_pc_operation(
        self,
        session_id: str,
        node_id: str,
        operation: PcEndpointOperation,
    ) -> PcOperationResult:
        for attempt in range(2):
            state = self._load_sim_state(session_id)
            if state is None:
                raise SessionNotFoundError(f"Session {session_id!r} not found")
            if node_id in state.switches:
                return PcOperationResult(
                    node_id=node_id,
                    kind=operation.kind,
                    success=False,
                    is_real_emulation=False,
                    error=f"{node_id} is a simulated switch, not a Lab PC.",
                )
            if node_id not in state.pcs:
                raise NodeNotFoundError(
                    f"Node {node_id!r} not found in session {session_id!r}"
                )

            pc = state.pcs[node_id]
            ip_val = pc.ipv4
            mask_val = (
                str(ipaddress.IPv4Network(f"0.0.0.0/{pc.prefix_len}").netmask)
                if pc.prefix_len is not None
                else None
            )
            gw_val = pc.gateway
            op_state = derive_operational_state(state)
            link_up = op_state.pc_links_up.get(node_id, False)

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
                assert operation.target_ip is not None
                target_ip = operation.target_ip
                reach = can_reach(state, node_id, target_ip)
                count = operation.count
                lines: list[str] = [f"Pinging {target_ip} with 32 bytes of data:"]
                rtts: list[int] = []
                if reach.reachable:
                    for seq in range(1, count + 1):
                        rtt = deterministic_rtt_ms(node_id, target_ip, seq)
                        rtts.append(rtt)
                        lines.append(
                            f"Reply from {target_ip}: bytes=32 time={rtt}ms TTL={reach.ttl}"
                        )
                    stats = PingStats(
                        transmitted=count,
                        received=count,
                        packet_loss_pct=0.0,
                        rtt_min_ms=float(min(rtts)),
                        rtt_avg_ms=float(round(sum(rtts) / len(rtts))),
                        rtt_max_ms=float(max(rtts)),
                    )
                else:
                    fail_line = failure_text_for_reason(reach.reason_code)
                    for _ in range(count):
                        lines.append(fail_line)
                    stats = PingStats(
                        transmitted=count,
                        received=0,
                        packet_loss_pct=100.0,
                    )

                lines.append(
                    f"Packets: Sent = {count}, Received = {stats.received}, Lost = {count - stats.received} ({int(stats.packet_loss_pct)}% loss)"
                )

                if (
                    reach.reachable
                    and reach.next_hop_ip is not None
                    and reach.next_hop_mac is not None
                    and pc.arp_table.get(reach.next_hop_ip) != reach.next_hop_mac
                ):
                    next_state = state.model_copy(deep=True)
                    next_state.pcs[node_id].arp_table[reach.next_hop_ip] = reach.next_hop_mac
                    next_state.revision += 1
                    if not self._save_state_if_revision(
                        session_id, next_state, state.revision
                    ):
                        if attempt == 1:
                            raise OptimisticConcurrencyError(
                                "Concurrent state modification conflict."
                            )
                        continue

                return PcOperationResult(
                    node_id=node_id,
                    kind="ping",
                    success=reach.reachable,
                    is_real_emulation=False,
                    ping_stats=stats,
                    ping_lines=lines,
                    error=None if reach.reachable else failure_text_for_reason(reach.reason_code),
                    note="Simulated networking lab (deterministic reachability)",
                )

            if operation.kind == "arp":
                entries = [
                    {"ip": ip_k, "mac": pc.arp_table[ip_k], "type": "dynamic"}
                    for ip_k in sorted(pc.arp_table)
                ]
                return PcOperationResult(
                    node_id=node_id,
                    kind="arp",
                    success=True,
                    is_real_emulation=False,
                    ip_address=ip_val,
                    arp_entries=entries,
                    note=None if entries else "No ARP Entries Found.",
                )

            if operation.kind == "route_print":
                routes: list[dict[str, str]] = []
                if ip_val and mask_val and gw_val:
                    routes.append(
                        {
                            "destination": "0.0.0.0",
                            "netmask": "0.0.0.0",
                            "gateway": gw_val,
                            "interface": "nic0",
                        }
                    )
                return PcOperationResult(
                    node_id=node_id,
                    kind="route_print",
                    success=True,
                    is_real_emulation=False,
                    routes=routes,
                    note="Simulated Lab PC static route (not real Windows).",
                )

            if operation.kind == "refresh":
                next_state = state.model_copy(deep=True)
                next_pc = next_state.pcs[node_id]
                changed = len(next_pc.arp_table) > 0
                if changed:
                    next_pc.arp_table = {}
                    next_state.revision += 1
                    if not self._save_state_if_revision(
                        session_id, next_state, state.revision
                    ):
                        if attempt == 1:
                            raise OptimisticConcurrencyError(
                                "Concurrent state modification conflict."
                            )
                        continue
                return PcOperationResult(
                    node_id=node_id,
                    kind="refresh",
                    success=True,
                    is_real_emulation=False,
                    ip_address=next_pc.ipv4,
                    netmask=(
                        str(
                            ipaddress.IPv4Network(
                                f"0.0.0.0/{next_pc.prefix_len}"
                            ).netmask
                        )
                        if next_pc.prefix_len is not None
                        else None
                    ),
                    gateway=next_pc.gateway,
                    note=(
                        "Simulated Lab PC ARP cache cleared and link re-evaluated."
                    ),
                )

            if operation.kind == "ipconfig_renew":
                return PcOperationResult(
                    node_id=node_id,
                    kind="ipconfig_renew",
                    success=True,
                    is_real_emulation=False,
                    ip_address=ip_val,
                    netmask=mask_val,
                    gateway=gw_val,
                    addressing_mode="Static",
                )

            return PcOperationResult(
                node_id=node_id,
                kind=operation.kind,
                success=True,
                is_real_emulation=False,
                ip_address=ip_val,
                netmask=mask_val,
                gateway=gw_val,
                interface_name="nic0",
                mac_address=pc_mac(node_id),
                link_up=link_up,
                addressing_mode="Static",
                note="Simulated Lab PC (not real Windows)",
            )

        raise OptimisticConcurrencyError("Concurrent state modification conflict.")

    async def reset_session(
        self, session_id: str, spec: ProvisionSessionSpec
    ) -> RuntimeProvisionResult:
        if self._load_sim_state(session_id) is None:
            raise SessionNotFoundError(f"Session {session_id!r} not found")
        return await self.provision_session(spec)

    async def destroy_session(
        self, session_id: str, runtime_reference: Optional[str]
    ) -> CleanupResult:
        self._memory_states.pop(session_id, None)
        if self._repo is not None and self._repo.get(session_id) is not None:
            self._repo.save_sim_state_json(session_id, None)
        return CleanupResult(
            runtime_reference=runtime_reference or f"sim-{session_id}",
            provider=self.provider_name,
            destroyed=True,
        )

    async def inspect_cleanup(
        self, runtime_reference: str
    ) -> CleanupInspectionResult:
        session_id = runtime_reference.removeprefix("sim-")
        remaining: list[str] = []
        if session_id in self._memory_states:
            remaining.append(session_id)
        return CleanupInspectionResult(
            runtime_reference=runtime_reference,
            provider=self.provider_name,
            clean=len(remaining) == 0,
            remaining_resources=remaining,
        )
