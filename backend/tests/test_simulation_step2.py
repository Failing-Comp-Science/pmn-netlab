from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, settings
from app.db.database import create_db_engine, create_session_factory
from app.db.migrations import run_migrations
from app.db.repository import SessionRepository
from app.main import create_app
from app.runtime.simulator_adapter import SimulatorRuntimeAdapter
from app.services.lab_loader import load_all_labs
from app.simulation.derive import derive_operational_state
from app.simulation.pc_cli import PC_PROMPT, execute_pc_command
from app.simulation.reachability import can_reach
from app.simulation.state import (
    PC_TABLE,
    LabSimState,
    TerminalContext,
    dump_state,
    initial_lab_state,
    load_state,
)
from app.simulation.switch_cli import execute_switch_command
from app.simulation.tasks import evaluate_tasks

SW1_SOLUTION = [
    "enable",
    "configure terminal",
    "vlan 10",
    "name SALES",
    "vlan 20",
    "name ENGINEERING",
    "exit",
    "interface range fa0/1 - 3",
    "switchport mode access",
    "switchport access vlan 10",
    "spanning-tree portfast",
    "interface range fa0/4 - 5",
    "switchport mode access",
    "switchport access vlan 20",
    "spanning-tree portfast",
    "interface range gi0/1 - 2",
    "channel-group 1 mode active",
    "interface port-channel 1",
    "switchport trunk encapsulation dot1q",
    "switchport mode trunk",
    "switchport trunk allowed vlan 10,20",
    "exit",
    "ip routing",
    "interface vlan 10",
    "ip address 192.168.10.1 255.255.255.0",
    "no shutdown",
    "interface vlan 20",
    "ip address 192.168.20.1 255.255.255.0",
    "no shutdown",
    "end",
]

SW2_SOLUTION = [
    "enable",
    "configure terminal",
    "vlan 10",
    "name SALES",
    "vlan 20",
    "name ENGINEERING",
    "exit",
    "interface range fa0/1 - 3",
    "switchport mode access",
    "switchport access vlan 20",
    "spanning-tree portfast",
    "interface range gi0/1 - 2",
    "channel-group 1 mode active",
    "interface port-channel 1",
    "switchport trunk encapsulation dot1q",
    "switchport mode trunk",
    "switchport trunk allowed vlan 10,20",
    "end",
]


def _run_sw(state: LabSimState, node: str, cmds: list[str]) -> LabSimState:
    cur = state
    ctx = TerminalContext()
    for cmd in cmds:
        res = execute_switch_command(cur, node, ctx, cmd)
        cur = res.updated_state
        ctx = res.updated_terminal_context
    return cur


def _solved_state() -> LabSimState:
    s = initial_lab_state()
    s = _run_sw(s, "SW1", SW1_SOLUTION)
    s = _run_sw(s, "SW2", SW2_SOLUTION)
    return s


def _lab():
    return load_all_labs(settings.labs_dir)["etherchannel-vlan-routing"]


# ---------------------------------------------------------------------------
# 1. Initial State Reachability
# ---------------------------------------------------------------------------


def test_initial_state_reachability() -> None:
    s = initial_lab_state()

    # Step 2.8: all PCs start preconfigured with planned addressing and empty ARP tables,
    # while switch host ports start unconfigured so nothing pings until switches are configured.
    for pc_name, exp_ip, exp_gw, _vlan in PC_TABLE:
        assert s.pcs[pc_name].ipv4 == exp_ip
        assert s.pcs[pc_name].prefix_len == 24
        assert s.pcs[pc_name].gateway == exp_gw
        assert s.pcs[pc_name].arp_table == {}

    for dst in ("192.168.10.12", "192.168.20.14", "192.168.10.1"):
        r = can_reach(s, "PC1", dst)
        assert r.reachable is False
        assert r.reason_code == "NO_LINK"

    # PC self-ping loopback succeeds when PC is configured
    r_self = can_reach(s, "PC1", "192.168.10.11")
    assert r_self.reachable is True
    assert r_self.reason_code == "LOOPBACK"


# ---------------------------------------------------------------------------
# 2. Full Solution, Alternative Ordering & Active/Passive LACP
# ---------------------------------------------------------------------------


def test_full_solution_56_pairs_gateways_and_all_six_tasks() -> None:
    lab = _lab()
    s = _solved_state()

    # Verify all 56 ordered PC pairs + both gateways
    pcs = sorted(s.pcs.keys())
    pair_count = 0
    for src in pcs:
        for dst in pcs:
            if src == dst:
                continue
            pair_count += 1
            res = can_reach(s, src, s.pcs[dst].ipv4)
            assert res.reachable is True, f"{src}->{dst} failed: {res}"
            same_vlan = s.pcs[src].target_vlan == s.pcs[dst].target_vlan
            assert res.ttl == (128 if same_vlan else 127)
        for gw in ("192.168.10.1", "192.168.20.1"):
            res_gw = can_reach(s, src, gw)
            assert res_gw.reachable is True, f"{src}->{gw} failed: {res_gw}"
    assert pair_count == 56

    ev_switches = evaluate_tasks(s, lab)
    assert ev_switches.all_passed is False
    assert ev_switches.completed_task_ids == [
        "task-1",
        "task-2",
        "task-3",
        "task-4",
        "task-5",
    ]
    assert ev_switches.by_id["task-6"].passed is False

    # Task 6 completes only after a qualifying learner-executed cross-switch VLAN 20 ping
    pc_ping = execute_pc_command(s, "PC7", "ping 192.168.20.14 -n 1")
    assert pc_ping.qualifying_cross_switch_ping is True
    s = pc_ping.updated_state

    ev = evaluate_tasks(s, lab)
    assert ev.all_passed is True
    assert len(ev.completed_task_ids) == 6
    assert all(ev.task_results.values())

    # Serialization round-trip preserves exact evaluation and objective latch
    reloaded = load_state(dump_state(s))
    assert evaluate_tasks(reloaded, lab).all_passed is True


def test_different_valid_order_and_active_passive_lacp() -> None:
    lab = _lab()
    s = initial_lab_state()

    # Configure routing/SVIs and member-first trunking, using active on SW1 and passive on SW2
    s = _run_sw(
        s,
        "SW1",
        [
            "enable",
            "conf t",
            "ip routing",
            "vlan 20",
            "vlan 10",
            "exit",
            "interface vlan 10",
            "ip address 192.168.10.1 255.255.255.0",
            "no shutdown",
            "interface vlan 20",
            "ip address 192.168.20.1 255.255.255.0",
            "no shutdown",
            "interface range gi0/1 - 2",
            "switchport mode trunk",
            "switchport trunk allowed vlan 10,20",
            "channel-group 1 mode active",
            "interface range fa0/4 - 5",
            "switchport mode access",
            "switchport access vlan 20",
            "interface range fa0/1 - 3",
            "switchport mode access",
            "switchport access vlan 10",
            "end",
        ],
    )
    s = _run_sw(
        s,
        "SW2",
        [
            "enable",
            "conf t",
            "vlan 10",
            "vlan 20",
            "interface range gi0/1 - 2",
            "switchport trunk encapsulation dot1q",
            "switchport mode trunk",
            "switchport trunk allowed vlan 10,20",
            "channel-group 1 mode passive",
            "interface range fa0/1 - 3",
            "switchport mode access",
            "switchport access vlan 20",
            "end",
        ],
    )

    ev_switches = evaluate_tasks(s, lab)
    assert ev_switches.completed_task_ids == [
        "task-1",
        "task-2",
        "task-3",
        "task-4",
        "task-5",
    ]
    s = execute_pc_command(s, "PC4", "ping 192.168.20.17 -n 1").updated_state
    ev = evaluate_tasks(s, lab)
    assert ev.all_passed is True, ev.by_id


# ---------------------------------------------------------------------------
# 3. Single-Element Failure Matrix
# ---------------------------------------------------------------------------


def test_single_omission_failure_cases() -> None:
    lab = _lab()

    # 3a. Missing VLAN 10 on SW2
    s_no_v10 = _run_sw(_solved_state(), "SW2", ["en", "conf t", "no vlan 10", "end"])
    ev = evaluate_tasks(s_no_v10, lab)
    assert ev.by_id["task-1"].passed is False
    assert ev.by_id["task-4"].passed is False
    assert ev.all_passed is False

    # 3b. Wrong access port (SW1 Fa0/4 unassigned)
    s_bad_acc = _run_sw(
        _solved_state(), "SW1", ["en", "conf t", "interface fa0/4", "no switchport access vlan", "end"]
    )
    ev = evaluate_tasks(s_bad_acc, lab)
    assert ev.by_id["task-2"].passed is False
    assert ev.by_id["task-6"].passed is False
    assert can_reach(s_bad_acc, "PC7", "192.168.20.14").reachable is False

    # 3c. Omitting one LACP member (Gi0/2 removed from Po1) -> traffic flows over survivor, Task 3 fails
    s_one_lacp = _run_sw(
        _solved_state(), "SW1", ["en", "conf t", "interface gi0/2", "no channel-group 1", "end"]
    )
    ev = evaluate_tasks(s_one_lacp, lab)
    assert ev.by_id["task-3"].passed is False
    assert can_reach(s_one_lacp, "PC1", "192.168.20.14").reachable is True

    # 3d. Passive/passive LACP -> Task 3 and Task 4 fail
    s_passive = _run_sw(
        _solved_state(),
        "SW1",
        ["en", "conf t", "interface range gi0/1 - 2", "channel-group 1 mode passive", "end"],
    )
    s_passive = _run_sw(
        s_passive,
        "SW2",
        ["en", "conf t", "interface range gi0/1 - 2", "channel-group 1 mode passive", "end"],
    )
    ev = evaluate_tasks(s_passive, lab)
    assert ev.by_id["task-3"].passed is False
    assert ev.by_id["task-4"].passed is False
    assert ev.all_passed is False

    # 3e. Trunk allowed list missing VLAN 20
    s_no_t20 = _run_sw(
        _solved_state(),
        "SW1",
        ["en", "conf t", "interface po1", "switchport trunk allowed vlan 10", "end"],
    )
    ev = evaluate_tasks(s_no_t20, lab)
    assert ev.by_id["task-4"].passed is False
    assert ev.by_id["task-6"].passed is False
    assert can_reach(s_no_t20, "PC1", "192.168.20.14").reachable is False

    # 3f. ip routing disabled -> same-VLAN SVI works, inter-VLAN fails
    s_no_route = _run_sw(_solved_state(), "SW1", ["en", "conf t", "no ip routing", "end"])
    ev = evaluate_tasks(s_no_route, lab)
    assert ev.by_id["task-5"].passed is False
    assert ev.by_id["task-6"].passed is False
    assert can_reach(s_no_route, "PC1", "192.168.10.1").reachable is True
    r_routed = can_reach(s_no_route, "PC1", "192.168.20.14")
    assert r_routed.reachable is False
    assert r_routed.reason_code == "ROUTING_DISABLED"

    # 3g. Missing SVI Vlan20
    s_no_svi20 = _run_sw(_solved_state(), "SW1", ["en", "conf t", "no interface vlan 20", "end"])
    ev = evaluate_tasks(s_no_svi20, lab)
    assert ev.by_id["task-5"].passed is False
    assert ev.by_id["task-6"].passed is False
    assert can_reach(s_no_svi20, "PC1", "192.168.20.14").reason_code == "NO_ROUTE"

    # 3h. Wrong SVI mask (/28 instead of /24 on Vlan20)
    s_bad_mask = _run_sw(
        _solved_state(),
        "SW1",
        ["en", "conf t", "interface vlan 20", "ip address 192.168.20.1 255.255.255.240", "end"],
    )
    ev = evaluate_tasks(s_bad_mask, lab)
    assert ev.by_id["task-5"].passed is False
    assert ev.by_id["task-6"].passed is False
    assert can_reach(s_bad_mask, "PC1", "192.168.20.17").reachable is False

    # 3i. Shutdown host port Fa0/1
    s_shut_pc1 = _run_sw(
        _solved_state(), "SW1", ["en", "conf t", "interface fa0/1", "shutdown", "end"]
    )
    ev = evaluate_tasks(s_shut_pc1, lab)
    assert ev.by_id["task-2"].passed is False
    assert ev.by_id["task-6"].passed is False
    assert can_reach(s_shut_pc1, "PC1", "192.168.10.12").reason_code == "NO_LINK"

    # 3j. Wrong or missing PC gateway -> same-VLAN works, routed fails
    s_bad_gw = _solved_state()
    s_bad_gw.pcs["PC1"].gateway = ""
    assert can_reach(s_bad_gw, "PC1", "192.168.10.12").reachable is True
    r_gw = can_reach(s_bad_gw, "PC1", "192.168.20.14")
    assert r_gw.reachable is False
    assert r_gw.reason_code == "NO_GATEWAY"
    res_cmd = execute_pc_command(s_bad_gw, "PC1", "ping 192.168.20.14 -n 1")
    assert "PING: transmit failed. General failure." in res_cmd.output
    assert evaluate_tasks(s_bad_gw, lab).by_id["task-6"].passed is False


def test_shutdown_one_po_member_still_forwards_and_native_vlan_mismatch() -> None:
    lab = _lab()
    # Shutting down Gi0/2 leaves Gi0/1 bundled -> traffic still flows, EtherChannel task fails
    s_one_down = _run_sw(
        _solved_state(), "SW1", ["en", "conf t", "interface gi0/2", "shutdown", "end"]
    )
    assert can_reach(s_one_down, "PC1", "192.168.20.14").reachable is True
    ev = evaluate_tasks(s_one_down, lab)
    assert ev.by_id["task-3"].passed is False
    assert ev.by_id["task-6"].passed is False
    # Qualifying cross-switch VLAN 20 ping still succeeds over the single surviving member and sets Task 6
    s_one_down_ping = execute_pc_command(s_one_down, "PC7", "ping 192.168.20.14 -n 1").updated_state
    assert evaluate_tasks(s_one_down_ping, lab).by_id["task-6"].passed is True

    # Native VLAN mismatch: SW1 Po1 native 10 vs SW2 Po1 native 1 drops untagged VLAN 10
    s_native = _run_sw(
        _solved_state(),
        "SW1",
        ["en", "conf t", "interface po1", "switchport trunk native vlan 10", "end"],
    )
    # SW1 Gi0/1..2 still have native 10 via Po1 propagation, SW2 has native 1
    op = derive_operational_state(s_native)
    assert op.links["link-uplink-a"].native_vlan_mismatch is True
    # VLAN 10 traffic is dropped across the mismatched trunk (e.g. if SW2 had a VLAN 10 port),
    # while tagged VLAN 20 still traverses and Task 4 detects the native mismatch.
    assert evaluate_tasks(s_native, lab).by_id["task-4"].passed is False


# ---------------------------------------------------------------------------
# 4. PC Commands, ARP Cache, Refresh, Determinism, and Switch Show Outputs
# ---------------------------------------------------------------------------


def test_pc_commands_arp_refresh_renew_and_validation() -> None:
    s = _solved_state()

    # ARP table starts empty
    arp0 = execute_pc_command(s, "PC1", "arp -a")
    assert "No ARP Entries Found." in arp0.output
    assert arp0.prompt == PC_PROMPT

    # Ping same-subnet PC2 populates PC2 MAC
    p_same = execute_pc_command(s, "PC1", "ping 192.168.10.12 -n 2")
    assert p_same.success is True
    assert "TTL=128" in p_same.output
    assert "Sent = 2, Received = 2, Lost = 0" in p_same.output
    s = p_same.updated_state
    assert "192.168.10.12" in s.pcs["PC1"].arp_table

    # Ping routed PC4 populates gateway MAC (not PC4's MAC)
    p_routed = execute_pc_command(s, "PC1", "ping 192.168.20.14 -n 3")
    assert p_routed.success is True
    assert "TTL=127" in p_routed.output
    s = p_routed.updated_state
    assert "192.168.10.1" in s.pcs["PC1"].arp_table
    assert "192.168.20.14" not in s.pcs["PC1"].arp_table

    # arp -a lists only resolved entries
    arp1 = execute_pc_command(s, "PC1", "arp -a")
    assert "192.168.10.12" in arp1.output
    assert "192.168.10.1" in arp1.output

    # Switch show mac address-table shows resolved PCs
    mac_tbl = execute_switch_command(
        s, "SW1", TerminalContext(mode="priv"), "show mac address-table"
    )
    assert "00:50:79:66:68:01" in mac_tbl.output

    # arp -d * clears ARP cache
    arp_del = execute_pc_command(s, "PC1", "arp -d *")
    s = arp_del.updated_state
    assert s.pcs["PC1"].arp_table == {}

    # Re-populate then test refresh (idempotent, clears only its own ARP, preserves configured IP/gw)
    s = execute_pc_command(s, "PC1", "ping 192.168.20.14 -n 1").updated_state
    ref1 = execute_pc_command(s, "PC1", "refresh")
    assert ref1.updated_state.pcs["PC1"].gateway == "192.168.10.1"
    assert ref1.updated_state.pcs["PC1"].arp_table == {}
    ref2 = execute_pc_command(ref1.updated_state, "PC1", "refresh")
    assert ref2.state_changed is False

    # ipconfig /renew & /release do not change address
    renew = execute_pc_command(s, "PC1", "ipconfig /renew")
    assert "statically configured" in renew.output
    rel = execute_pc_command(s, "PC1", "ipconfig /release")
    assert "statically configured" in rel.output

    # ifconfig & route print & ipconfig /all
    assert "inet 192.168.10.11" in execute_pc_command(s, "PC1", "ifconfig").output
    assert "192.168.10.1" in execute_pc_command(s, "PC1", "route print").output
    assert "DHCP Enabled" in execute_pc_command(s, "PC1", "ipconfig /all").output

    # Determinism check
    p_a = execute_pc_command(s, "PC1", "ping 192.168.20.14 -n 4")
    p_b = execute_pc_command(s, "PC1", "ping 192.168.20.14 -n 4")
    assert p_a.output == p_b.output

    # Invalid ping targets & unknown cmd
    for bad in (
        "ping 0.0.0.0",
        "ping 224.0.0.1",
        "ping 255.255.255.255",
        "ping 255.255.255.0",
        "ping 192.168.10.255",
        "ping pc4",
        "ping 192.168.20.14 -n 11",
        "ping 192.168.20.14; id",
    ):
        r_bad = execute_pc_command(s, "PC1", bad)
        assert r_bad.success is False
        assert r_bad.state_changed is False

    unk = execute_pc_command(s, "PC1", "foobar")
    assert "is not recognized as an internal or external command" in unk.output


def test_switch_show_ip_route_and_switch_ping() -> None:
    s_init = initial_lab_state()
    r_disabled = execute_switch_command(
        s_init, "SW1", TerminalContext(mode="priv"), "show ip route"
    )
    assert "% IP routing not enabled" in r_disabled.output

    s = _solved_state()
    r_enabled = execute_switch_command(
        s, "SW1", TerminalContext(mode="priv"), "show ip route"
    )
    assert "C        192.168.10.0/24 is directly connected, Vlan10" in r_enabled.output
    assert "C        192.168.20.0/24 is directly connected, Vlan20" in r_enabled.output

    sw_ping = execute_switch_command(
        s, "SW1", TerminalContext(mode="priv"), "ping 192.168.20.14"
    )
    assert "!!!!!" in sw_ping.output
    assert "100 percent (5/5)" in sw_ping.output


# ---------------------------------------------------------------------------
# 5. Repository CAS Concurrency & Conflict Retry
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_repository_cas_and_concurrent_terminal_edits(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'cas.db'}")
    run_migrations(engine)
    repo = SessionRepository(create_session_factory(engine))
    adapter = SimulatorRuntimeAdapter(repository=repo)

    from datetime import datetime
    from app.runtime.base import ProvisionSessionSpec

    now = datetime(2026, 5, 1, 12, 0, 0)
    repo.create(
        session_id="sess-cas",
        owner_reference="u1",
        lab_id="etherchannel-vlan-routing",
        runtime_provider="simulator",
        created_at=now,
        provisioning_deadline_at=now + timedelta(seconds=300),
    )
    lab = _lab()
    await adapter.provision_session(ProvisionSessionSpec(session_id="sess-cas", lab=lab))

    # Direct CAS test: two readers get revision=1, first saves, second is rejected
    s1 = repo.get_state("sess-cas")
    s2 = repo.get_state("sess-cas")
    assert s1 is not None and s2 is not None
    assert s1.revision == 1

    res1 = execute_switch_command(
        s1, "SW1", TerminalContext(mode="config_if", interfaces=["FastEthernet0/1"], interface_kind="physical"),
        "switchport access vlan 10",
    )
    res2 = execute_switch_command(
        s2, "SW1", TerminalContext(mode="config_if", interfaces=["FastEthernet0/2"], interface_kind="physical"),
        "switchport access vlan 10",
    )

    assert repo.save_state_if_revision("sess-cas", res1.updated_state, 1) is True
    assert repo.save_state_if_revision("sess-cas", res2.updated_state, 1) is False

    # Simulate conflict retry on adapter: simulate stale read by calling adapter when another edit lands
    orig_save = adapter._save_state_if_revision
    conflict_injected = {"done": False}

    def save_with_single_conflict(sid: str, new_state: LabSimState, expected_rev: int) -> bool:
        if not conflict_injected["done"]:
            conflict_injected["done"] = True
            # Another terminal sneaks in an edit on Fa0/3 at expected_rev
            cur = repo.get_state(sid)
            assert cur is not None
            sneak = execute_switch_command(
                cur,
                "SW1",
                TerminalContext(mode="config_if", interfaces=["FastEthernet0/3"], interface_kind="physical"),
                "switchport access vlan 10",
            )
            assert orig_save(sid, sneak.updated_state, expected_rev) is True
        return orig_save(sid, new_state, expected_rev)

    adapter._save_state_if_revision = save_with_single_conflict  # type: ignore[method-assign]
    retried = await adapter.execute_switch_command(
        "sess-cas",
        "SW1",
        TerminalContext(mode="config_if", interfaces=["FastEthernet0/2"], interface_kind="physical"),
        "switchport access vlan 10",
    )
    assert retried.configuration_changed is True

    final_state = repo.get_state("sess-cas")
    assert final_state is not None
    assert final_state.switches["SW1"].interfaces["FastEthernet0/1"].access_vlan == 10
    assert final_state.switches["SW1"].interfaces["FastEthernet0/2"].access_vlan == 10
    assert final_state.switches["SW1"].interfaces["FastEthernet0/3"].access_vlan == 10
    engine.dispose()


# ---------------------------------------------------------------------------
# 6. Full End-to-End API, Task Checker Regression, Flag Persistence & WS PC Console
# ---------------------------------------------------------------------------


def test_task_checker_flag_persistence_and_regression_after_breakage(tmp_path: Path) -> None:
    test_settings = Settings(
        labs_dir=settings.labs_dir,
        database_url=f"sqlite:///{tmp_path / 'step2_api.db'}",
        runtime_driver="simulator",
        flag_hmac_secret="step2-test-secret",
        rate_limit_enabled=False,
    )
    app = create_app(test_settings)

    with TestClient(app) as client:
        res = client.post("/api/sessions", json={"lab_id": "etherchannel-vlan-routing"})
        assert res.status_code == 201
        sid = res.json()["session_id"]

        # Initially 0 tasks complete, no flag
        t0 = client.get(f"/api/sessions/{sid}/state").json()["task_states"]
        assert t0["completed_task_ids"] == []
        assert t0["total_tasks"] == 6
        assert t0["all_passed"] is False
        assert t0["flag"] is None

        def run_node_cmd(node: str, ctx: dict, cmd: str) -> dict:
            r = client.post(
                f"/api/sessions/{sid}/nodes/{node}/command",
                json={"command": cmd, "terminal_context": ctx},
            )
            assert r.status_code == 200, r.text
            return r.json()

        # Configure SW1 and SW2 via HTTPS command endpoint
        ctx_sw1: dict = {}
        for cmd in SW1_SOLUTION:
            ctx_sw1 = run_node_cmd("SW1", ctx_sw1, cmd)["terminal_context"]

        ctx_sw2: dict = {}
        last_sw2: dict = {}
        for cmd in SW2_SOLUTION:
            last_sw2 = run_node_cmd("SW2", ctx_sw2, cmd)
            ctx_sw2 = last_sw2["terminal_context"]

        # Tasks 1-5 pass after switch configuration; Task 6 and flag wait for qualifying PC ping
        t_pass = last_sw2["task_states"]
        assert t_pass["all_passed"] is False
        assert t_pass["completed_task_ids"] == [
            "task-1",
            "task-2",
            "task-3",
            "task-4",
            "task-5",
        ]
        assert t_pass["flag"] is None

        # Routed ping (PC1 VLAN 10 -> PC4 VLAN 20) succeeds cleanly WITHOUT completing Task 6 or releasing flag
        ping_routed = run_node_cmd("PC1", {}, "ping 192.168.20.14 -n 2")
        assert ping_routed["prompt"] == "C:\\>"
        p_out = "\n".join(item["text"] for item in ping_routed["output_lines"])
        assert "Reply from 192.168.20.14: bytes=32" in p_out
        assert "TTL=127" in p_out
        assert "Objective reached" not in p_out
        assert ping_routed["task_states"]["all_passed"] is False
        assert "task-6" not in ping_routed["task_states"]["completed_task_ids"]
        assert ping_routed["flag"] is None
        assert any(item["delay_ms"] > 0 for item in ping_routed["output_lines"])

        # Qualifying cross-switch same-VLAN ping (PC7 -> PC4 in VLAN 20) completes Task 6 AND releases flag!
        ping_v20 = run_node_cmd("PC7", {}, "ping 192.168.20.14 -n 2")
        v20_out = "\n".join(item["text"] for item in ping_v20["output_lines"])
        assert "*** Objective reached: cross-switch connectivity in VLAN 20 ***" in v20_out
        assert ping_v20["task_states"]["all_passed"] is True
        assert "task-6" in ping_v20["task_states"]["completed_task_ids"]
        released_flag = ping_v20["flag"]
        assert isinstance(released_flag, str) and released_flag.startswith("NETLAB{ec_vlan_")
        assert f"Flag: {released_flag}" in v20_out

        # Break trunk (remove VLAN 20) after flag release -> Task 4 regresses, Task 6 & flag stay latched!
        for cmd in ("enable", "conf t", "interface po1", "switchport trunk allowed vlan 10", "end"):
            ctx_sw1 = run_node_cmd("SW1", ctx_sw1, cmd)["terminal_context"]

        t_after_body = client.get(f"/api/sessions/{sid}/state").json()
        t_after = t_after_body["task_states"]
        assert t_after["all_passed"] is False
        assert "task-4" not in t_after["completed_task_ids"]
        assert "task-6" in t_after["completed_task_ids"]
        assert t_after["flag"] == released_flag
        assert t_after_body["flag"] == released_flag

        # Flag submission remains valid
        sub = client.post(
            f"/api/sessions/{sid}/flag", json={"flag": released_flag}
        ).json()
        assert sub["valid"] is True
