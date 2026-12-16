"""Pure, state-derived task evaluation for the fixed educational simulator.

Evaluates lab tasks strictly against a deep copy of `LabSimState` using
`derive_operational_state` and `can_reach`. Never executes CLI commands, never
reads command history, and never includes solution syntax in learner messages.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.schemas.lab import LabDefinition
from app.simulation.derive import derive_operational_state, member_status
from app.simulation.state import LabSimState


class TaskEvaluation(BaseModel):
    task_id: str
    passed: bool
    message: str
    missing: list[str] = Field(default_factory=list)


class TaskSuiteEvaluation(BaseModel):
    tasks: list[TaskEvaluation] = Field(default_factory=list)
    by_id: dict[str, TaskEvaluation] = Field(default_factory=dict)
    completed_task_ids: list[str] = Field(default_factory=list)
    task_results: dict[str, bool] = Field(default_factory=dict)
    all_passed: bool = False


def _short_port(port: str) -> str:
    if port.startswith("FastEthernet"):
        return "Fa" + port[len("FastEthernet") :]
    if port.startswith("GigabitEthernet"):
        return "Gi" + port[len("GigabitEthernet") :]
    return port


def evaluate_tasks(
    lab_state: LabSimState,
    lab_definition: LabDefinition,
) -> TaskSuiteEvaluation:
    """Evaluate all lab tasks against a copy of `lab_state`."""
    state = lab_state.model_copy(deep=True)
    op = derive_operational_state(state)
    targets = lab_definition.targets

    # Derive expected targets from lab.yaml when present, else fixed lab defaults
    expected_vlan_ids = (
        [v.id for v in targets.vlans] if targets and targets.vlans else [10, 20]
    )
    expected_access = (
        dict(targets.access_ports)
        if targets and targets.access_ports
        else {
            "SW1.FastEthernet0/1": 10,
            "SW1.FastEthernet0/2": 10,
            "SW1.FastEthernet0/3": 10,
            "SW1.FastEthernet0/4": 20,
            "SW1.FastEthernet0/5": 20,
            "SW2.FastEthernet0/1": 20,
            "SW2.FastEthernet0/2": 20,
            "SW2.FastEthernet0/3": 20,
        }
    )
    ec_id = targets.etherchannel.id if targets and targets.etherchannel else 1
    ec_members = (
        list(targets.etherchannel.members)
        if targets and targets.etherchannel and targets.etherchannel.members
        else [
            "SW1.GigabitEthernet0/1",
            "SW1.GigabitEthernet0/2",
            "SW2.GigabitEthernet0/1",
            "SW2.GigabitEthernet0/2",
        ]
    )
    ec_allowed = (
        list(targets.etherchannel.allowed_vlans)
        if targets and targets.etherchannel and targets.etherchannel.allowed_vlans
        else [10, 20]
    )
    router_node = (
        targets.routing.router_node
        if targets and targets.routing
        else "SW1"
    )
    expected_svis = (
        [(s.vlan, s.ip, s.prefix_len) for s in targets.routing.svis]
        if targets and targets.routing and targets.routing.svis
        else [
            (10, "192.168.10.1", 24),
            (20, "192.168.20.1", 24),
        ]
    )

    evals_by_id: dict[str, TaskEvaluation] = {}

    # Task 1: VLANs 10 and 20 exist on both switches
    t1_missing: list[str] = []
    for sw_id in sorted(state.switches):
        sw = state.switches[sw_id]
        for vid in expected_vlan_ids:
            if vid not in sw.vlans:
                t1_missing.append(f"VLAN {vid} is missing on {sw_id}")
    evals_by_id["task-1"] = TaskEvaluation(
        task_id="task-1",
        passed=len(t1_missing) == 0,
        message=(
            "Required VLANs exist on both switches."
            if not t1_missing
            else f"Missing {len(t1_missing)} required VLAN definition(s)."
        ),
        missing=t1_missing,
    )

    # Task 2: Access ports assigned to target VLANs and operationally up
    t2_missing: list[str] = []
    for ref, req_vlan in expected_access.items():
        sw_id, port_name = ref.split(".", 1)
        sw = state.switches.get(sw_id)
        if sw is None or port_name not in sw.interfaces:
            t2_missing.append(f"{ref} does not exist")
            continue
        intf = sw.interfaces[port_name]
        if not intf.admin_up:
            t2_missing.append(f"{sw_id} {_short_port(port_name)} is administratively down")
        elif intf.channel_group is not None:
            t2_missing.append(f"{sw_id} {_short_port(port_name)} should not be in a channel group")
        elif intf.mode != "access":
            t2_missing.append(f"{sw_id} {_short_port(port_name)} is not in access mode")
        elif intf.access_vlan != req_vlan:
            t2_missing.append(
                f"{sw_id} {_short_port(port_name)} is in VLAN {intf.access_vlan}, expected VLAN {req_vlan}"
            )
        elif req_vlan not in sw.vlans:
            t2_missing.append(f"VLAN {req_vlan} does not exist on {sw_id}")
    evals_by_id["task-2"] = TaskEvaluation(
        task_id="task-2",
        passed=len(t2_missing) == 0,
        message=(
            "All host access ports are assigned to the target VLANs."
            if not t2_missing
            else f"{len(t2_missing)} host port assignment issue(s) remaining."
        ),
        missing=t2_missing,
    )

    # Task 3: EtherChannel Po1 bundled (SU) with BOTH Gi0/1 and Gi0/2 as (P) on BOTH switches
    t3_missing: list[str] = []
    for sw_id in sorted(state.switches):
        po_info = op.port_channels[sw_id].get(ec_id)
        if po_info is None:
            t3_missing.append(f"Port-channel{ec_id} is not configured on {sw_id}")
            continue
        if not po_info.admin_up:
            t3_missing.append(f"Port-channel{ec_id} is administratively down on {sw_id}")
        elif not po_info.operational_up:
            t3_missing.append(f"Port-channel{ec_id} is not bundled/up on {sw_id}")
    for ref in ec_members:
        sw_id, port_name = ref.split(".", 1)
        sw = state.switches.get(sw_id)
        if sw is None or port_name not in sw.interfaces:
            t3_missing.append(f"{ref} is missing")
            continue
        intf = sw.interfaces[port_name]
        st = member_status(state, sw_id, port_name)
        if intf.channel_group != ec_id or st != "bundled":
            t3_missing.append(
                f"{sw_id} {_short_port(port_name)} is not bundled in Port-channel{ec_id} (status: {st})"
            )
    evals_by_id["task-3"] = TaskEvaluation(
        task_id="task-3",
        passed=len(t3_missing) == 0,
        message=(
            f"Port-channel{ec_id} is bundled with both uplinks on SW1 and SW2."
            if not t3_missing
            else f"EtherChannel bundle incomplete ({len(t3_missing)} issue(s))."
        ),
        missing=t3_missing,
    )

    # Task 4: Po1 is an operational trunk allowing VLANs 10 and 20 on both ends
    t4_missing: list[str] = []
    native_vlans: set[int] = set()
    for sw_id in sorted(state.switches):
        sw = state.switches[sw_id]
        po_info = op.port_channels[sw_id].get(ec_id)
        if po_info is None or not po_info.operational_up:
            t4_missing.append(f"{sw_id} Port-channel{ec_id} is not operationally up")
            continue
        if po_info.effective_mode != "trunk":
            t4_missing.append(f"{sw_id} Port-channel{ec_id} is not trunking")
            continue
        native_vlans.add(po_info.native_vlan)
        for req_vid in ec_allowed:
            if req_vid not in sw.vlans:
                t4_missing.append(f"VLAN {req_vid} is missing on {sw_id}")
            elif po_info.allowed_vlans is not None and req_vid not in po_info.allowed_vlans:
                t4_missing.append(
                    f"{sw_id} Port-channel{ec_id} trunk does not allow VLAN {req_vid}"
                )
    if len(native_vlans) > 1:
        t4_missing.append("Port-channel1 native VLAN differs between SW1 and SW2")
    evals_by_id["task-4"] = TaskEvaluation(
        task_id="task-4",
        passed=len(t4_missing) == 0,
        message=(
            f"Port-channel{ec_id} is trunking VLANs {', '.join(map(str, ec_allowed))} on both switches."
            if not t4_missing
            else f"Trunk configuration incomplete ({len(t4_missing)} issue(s))."
        ),
        missing=t4_missing,
    )

    # Task 5: SW1 has ip routing enabled and SVIs up/up with target IP/mask
    t5_missing: list[str] = []
    r_sw = state.switches.get(router_node)
    if r_sw is None:
        t5_missing.append(f"Router switch {router_node} missing")
    else:
        if not r_sw.ip_routing:
            t5_missing.append(f"IP routing is disabled on {router_node}")
        for vid, exp_ip, exp_prefix in expected_svis:
            svi_info = op.svis[router_node].get(vid)
            if svi_info is None:
                t5_missing.append(f"{router_node} SVI Vlan{vid} is not configured")
                continue
            if not svi_info.admin_up:
                t5_missing.append(f"{router_node} Vlan{vid} is administratively down")
            elif not svi_info.up_up:
                t5_missing.append(f"{router_node} Vlan{vid} line protocol is down")
            if svi_info.ipv4 != exp_ip or svi_info.prefix_len != exp_prefix:
                t5_missing.append(
                    f"{router_node} Vlan{vid} address does not match {exp_ip}/{exp_prefix}"
                )
    evals_by_id["task-5"] = TaskEvaluation(
        task_id="task-5",
        passed=len(t5_missing) == 0,
        message=(
            f"{router_node} SVIs and IP routing are operational."
            if not t5_missing
            else f"Inter-VLAN routing incomplete ({len(t5_missing)} issue(s))."
        ),
        missing=t5_missing,
    )

    # Task 6: Completed only after a learner-executed cross-switch same-VLAN PC ping event
    t6_passed = bool(state.objectives.cross_switch_ping)
    t6_missing: list[str] = (
        []
        if t6_passed
        else [
            "From a VLAN 20 host on one switch, ping a VLAN 20 host on the other switch across Port-channel 1."
        ]
    )

    evals_by_id["task-6"] = TaskEvaluation(
        task_id="task-6",
        passed=t6_passed,
        message=(
            "Cross-switch VLAN 20 host ping verified."
            if t6_passed
            else "Ping from a VLAN 20 host on one switch to a VLAN 20 host on the other switch across the EtherChannel."
        ),
        missing=t6_missing,
    )

    ordered_evals: list[TaskEvaluation] = []
    for task_def in lab_definition.tasks:
        ev = evals_by_id.get(task_def.id)
        if ev is not None:
            ordered_evals.append(ev)

    completed_ids = [ev.task_id for ev in ordered_evals if ev.passed]
    results_map = {ev.task_id: ev.passed for ev in ordered_evals}
    by_id = {ev.task_id: ev for ev in ordered_evals}
    all_passed = len(ordered_evals) > 0 and all(ev.passed for ev in ordered_evals)

    return TaskSuiteEvaluation(
        tasks=ordered_evals,
        by_id=by_id,
        completed_task_ids=completed_ids,
        task_results=results_map,
        all_passed=all_passed,
    )
