from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, settings
from app.main import create_app
from app.services.lab_loader import load_all_labs
from app.simulation import initial_lab_state
from app.simulation.pc_cli import execute_pc_command
from app.simulation.reachability import can_reach
from app.simulation.state import PC_TABLE, LabSimState
from app.simulation.switch_cli import TerminalContext, execute_switch_command
from app.simulation.tasks import evaluate_tasks


def _lab():
    return load_all_labs(settings.labs_dir)["etherchannel-vlan-routing"]


def _sw_run(state: LabSimState, node_id: str, cmds: list[str]) -> tuple[LabSimState, str]:
    ctx = TerminalContext(mode="user")
    outputs: list[str] = []
    for cmd in cmds:
        res = execute_switch_command(state, node_id, ctx, cmd)
        state = res.updated_state
        ctx = res.updated_terminal_context
        if res.output:
            outputs.append(res.output)
    return state, "\n".join(outputs)


def _assign_pcs_only(state: LabSimState, subset: list[str] | None = None) -> LabSimState:
    cur = state
    for pc_name, ip_val, gw_val, _vlan in PC_TABLE:
        if subset is not None and pc_name not in subset:
            continue
        res = execute_pc_command(
            cur,
            pc_name,
            f'netsh interface ip set address name="Ethernet" static {ip_val} 255.255.255.0 {gw_val}',
        )
        assert res.success is True, f"{pc_name}: {res.output}"
        cur = res.updated_state
    return cur


def test_initial_preconfigured_pcs_with_unconfigured_switches_cannot_ping() -> None:
    s = initial_lab_state()

    # Step 2.8: PCs start with planned IPs, empty ARP; switch ports start unconfigured so nothing pings
    ip_out = execute_pc_command(s, "PC1", "ipconfig").output
    assert "192.168.10.11" in ip_out
    assert "192.168.10.1" in ip_out

    ifc_out = execute_pc_command(s, "PC1", "ifconfig").output
    assert "eth0:" in ifc_out
    assert "inet 192.168.10.11" in ifc_out

    rt_out = execute_pc_command(s, "PC1", "route print").output
    assert "0.0.0.0" in rt_out

    netsh_show = execute_pc_command(s, "PC1", "netsh interface ip show config").output
    assert "192.168.10.11" in netsh_show

    renew_out = execute_pc_command(s, "PC1", "ipconfig /renew").output
    assert "statically configured" in renew_out

    # Host-to-host and gateway pings all fail because switch host ports start unconfigured
    for pc_name, dst in (
        ("PC1", "192.168.10.12"),
        ("PC7", "192.168.20.14"),
        ("PC1", "192.168.10.1"),
    ):
        r = can_reach(s, pc_name, dst)
        assert r.reachable is False
        assert r.reason_code == "NO_LINK"

    # Unconfigured PC still triggers NOT_CONFIGURED -> general failure
    s_unconf = s.model_copy(deep=True)
    s_unconf.pcs["PC1"].ipv4 = None
    s_unconf.pcs["PC1"].prefix_len = None
    s_unconf.pcs["PC1"].gateway = None
    p_unconf = execute_pc_command(s_unconf, "PC1", "ping 192.168.10.12 -n 1")
    assert p_unconf.success is False
    assert "PING: transmit failed. General failure." in p_unconf.output

    # Switch show outputs agree: unassigned ports & absent from show vlan brief
    _, st_out = _sw_run(s, "SW1", ["en", "show interfaces status"])
    assert "unassigned" in st_out
    _, vb_out = _sw_run(s, "SW1", ["en", "show vlan brief"])
    assert "Fa0/1" not in vb_out
    assert "Fa0/4" not in vb_out


def test_l2_port_staging_vlans_missing_vlan_inactive_and_same_switch_rules() -> None:
    # 1. IPs set on PC1 & PC2, but no VLANs / unassigned ports -> NO ping
    s = _assign_pcs_only(initial_lab_state(), ["PC1", "PC2"])
    assert can_reach(s, "PC1", "192.168.10.12").reachable is False

    # PC can ping its own IP once configured
    assert can_reach(s, "PC1", "192.168.10.11").reason_code == "LOOPBACK"

    # 2. VLANs created on SW1, ports still unassigned -> NO ping
    s, _ = _sw_run(s, "SW1", ["en", "conf t", "vlan 10", "vlan 20", "end"])
    assert can_reach(s, "PC1", "192.168.10.12").reachable is False

    # 3. Assign ports explicitly to VLAN 10 -> ONLY after BOTH PC1 and PC2 ports have mode access + vlan 10
    s, _ = _sw_run(
        s,
        "SW1",
        [
            "en",
            "conf t",
            "interface fa0/1",
            "switchport mode access",
            "switchport access vlan 10",
            "end",
        ],
    )
    assert can_reach(s, "PC1", "192.168.10.12").reachable is False

    s, _ = _sw_run(
        s,
        "SW1",
        [
            "en",
            "conf t",
            "interface fa0/2",
            "switchport mode access",
            "switchport access vlan 10",
            "end",
        ],
    )
    r_same = can_reach(s, "PC1", "192.168.10.12")
    assert r_same.reachable is True
    assert r_same.ttl == 128

    # 4. Port assigned to missing VLAN does NOT auto-create it and stays inactive until created
    s2 = _assign_pcs_only(initial_lab_state(), ["PC7", "PC8"])
    s2, out_assign = _sw_run(
        s2,
        "SW1",
        [
            "en",
            "conf t",
            "interface range fa0/4 - 5",
            "switchport mode access",
            "switchport access vlan 20",
            "end",
        ],
    )
    assert "% Access VLAN 20 does not exist; the port stays inactive until it is created." in out_assign
    assert 20 not in s2.switches["SW1"].vlans
    _, int_st = _sw_run(s2, "SW1", ["en", "show interfaces status"])
    assert "inactive" in int_st
    assert can_reach(s2, "PC7", "192.168.20.18").reachable is False

    # Creating VLAN 20 later activates the ports WITHOUT retyping switchport commands
    s2, _ = _sw_run(s2, "SW1", ["en", "conf t", "vlan 20", "end"])
    assert can_reach(s2, "PC7", "192.168.20.18").reachable is True


def test_inter_switch_requires_operational_po1_bundle_and_trunk() -> None:
    base = _assign_pcs_only(initial_lab_state(), ["PC7", "PC4"])
    for sw_name, port in (("SW1", "fa0/4"), ("SW2", "fa0/1")):
        base, _ = _sw_run(
            base,
            sw_name,
            [
                "en",
                "conf t",
                "vlan 20",
                f"interface {port}",
                "switchport mode access",
                "switchport access vlan 20",
                "end",
            ],
        )

    # a) Lone trunk on Gi0/1 without channel-group -> NO forwarding
    s_lone = base.model_copy(deep=True)
    for sw_name in ("SW1", "SW2"):
        s_lone, _ = _sw_run(
            s_lone,
            sw_name,
            [
                "en",
                "conf t",
                "interface gi0/1",
                "switchport trunk encapsulation dot1q",
                "switchport mode trunk",
                "switchport trunk allowed vlan 20",
                "end",
            ],
        )
    assert can_reach(s_lone, "PC7", "192.168.20.14").reachable is False
    _, tr_out = _sw_run(s_lone, "SW1", ["en", "show interfaces trunk"])
    assert tr_out == ""

    # b) Passive/passive LACP -> NO forwarding, no flag
    s_pas = base.model_copy(deep=True)
    for sw_name in ("SW1", "SW2"):
        s_pas, _ = _sw_run(
            s_pas,
            sw_name,
            [
                "en",
                "conf t",
                "interface range gi0/1 - 2",
                "channel-group 1 mode passive",
                "interface po1",
                "switchport trunk encapsulation dot1q",
                "switchport mode trunk",
                "switchport trunk allowed vlan 20",
                "end",
            ],
        )
    assert can_reach(s_pas, "PC7", "192.168.20.14").reachable is False

    # c) Bundled Po1 without trunk mode (left unconfigured or access) -> NO cross-switch forwarding
    s_notrunk = base.model_copy(deep=True)
    for sw_name in ("SW1", "SW2"):
        s_notrunk, _ = _sw_run(
            s_notrunk,
            sw_name,
            [
                "en",
                "conf t",
                "interface range gi0/1 - 2",
                "channel-group 1 mode active",
                "end",
            ],
        )
    assert can_reach(s_notrunk, "PC7", "192.168.20.14").reachable is False

    # d) Po1 trunking, but VLAN 20 missing from allowed list on SW1 -> NO forwarding
    s_bad_allow = s_notrunk.model_copy(deep=True)
    s_bad_allow, _ = _sw_run(
        s_bad_allow,
        "SW1",
        [
            "en",
            "conf t",
            "interface po1",
            "switchport trunk encapsulation dot1q",
            "switchport mode trunk",
            "switchport trunk allowed vlan 10",
            "end",
        ],
    )
    s_bad_allow, _ = _sw_run(
        s_bad_allow,
        "SW2",
        [
            "en",
            "conf t",
            "interface po1",
            "switchport trunk encapsulation dot1q",
            "switchport mode trunk",
            "switchport trunk allowed vlan 10,20",
            "end",
        ],
    )
    assert can_reach(s_bad_allow, "PC7", "192.168.20.14").reachable is False

    # e) Fix allowed VLAN 20 on SW1 -> cross-switch ping succeeds!
    s_ok, _ = _sw_run(
        s_bad_allow,
        "SW1",
        ["en", "conf t", "interface po1", "switchport trunk allowed vlan 10,20", "end"],
    )
    res_ok = can_reach(s_ok, "PC7", "192.168.20.14")
    assert res_ok.reachable is True
    assert res_ok.ttl == 128

    # f) One member shut down -> surviving member still forwards, Task 3 fails
    s_shut, _ = _sw_run(s_ok, "SW1", ["en", "conf t", "interface gi0/2", "shutdown", "end"])
    assert can_reach(s_shut, "PC7", "192.168.20.14").reachable is True
    assert evaluate_tasks(s_shut, _lab()).by_id["task-3"].passed is False


def test_routed_ping_prerequisites_and_svi_failures() -> None:
    s = _assign_pcs_only(initial_lab_state(), ["PC1", "PC4"])
    s, _ = _sw_run(
        s,
        "SW1",
        [
            "en",
            "conf t",
            "vlan 10",
            "vlan 20",
            "interface fa0/1",
            "switchport mode access",
            "switchport access vlan 10",
            "interface range gi0/1 - 2",
            "channel-group 1 mode active",
            "interface po1",
            "switchport trunk encapsulation dot1q",
            "switchport mode trunk",
            "switchport trunk allowed vlan 10,20",
            "end",
        ],
    )
    s, _ = _sw_run(
        s,
        "SW2",
        [
            "en",
            "conf t",
            "vlan 10",
            "vlan 20",
            "interface fa0/1",
            "switchport mode access",
            "switchport access vlan 20",
            "interface range gi0/1 - 2",
            "channel-group 1 mode active",
            "interface po1",
            "switchport trunk encapsulation dot1q",
            "switchport mode trunk",
            "switchport trunk allowed vlan 10,20",
            "end",
        ],
    )

    # Pinging unconfigured SVI fails
    assert can_reach(s, "PC1", "192.168.10.1").reachable is False

    # PC1 without gateway fails routed ping with NO_GATEWAY
    s_nogw = execute_pc_command(s, "PC1", "ip 192.168.10.11 255.255.255.0").updated_state
    assert can_reach(s_nogw, "PC1", "192.168.20.14").reason_code == "NO_GATEWAY"

    # With gateway on PC1, still no SVIs -> NO_GATEWAY_PATH
    assert can_reach(s, "PC1", "192.168.20.14").reason_code == "NO_GATEWAY_PATH"

    # Add Vlan10 only (no ip routing, missing Vlan20)
    s, _ = _sw_run(
        s,
        "SW1",
        [
            "en",
            "conf t",
            "interface vlan 10",
            "ip address 192.168.10.1 255.255.255.0",
            "no shutdown",
            "end",
        ],
    )
    assert can_reach(s, "PC1", "192.168.10.1").reachable is True
    assert can_reach(s, "PC1", "192.168.20.14").reason_code == "ROUTING_DISABLED"

    # Enable ip routing, still missing Vlan20 -> NO_ROUTE
    s, _ = _sw_run(s, "SW1", ["en", "conf t", "ip routing", "end"])
    assert can_reach(s, "PC1", "192.168.20.14").reason_code == "NO_ROUTE"

    # Add Vlan20 -> routed ping PC1 -> PC4 succeeds with TTL=127!
    s, _ = _sw_run(
        s,
        "SW1",
        [
            "en",
            "conf t",
            "interface vlan 20",
            "ip address 192.168.20.1 255.255.255.0",
            "no shutdown",
            "end",
        ],
    )
    routed = can_reach(s, "PC1", "192.168.20.14")
    assert routed.reachable is True
    assert routed.ttl == 127


def test_pc_address_validation_duplicates_and_arp_clear() -> None:
    s = initial_lab_state()
    s, _ = _sw_run(
        s,
        "SW1",
        [
            "en",
            "conf t",
            "vlan 10",
            "interface fa0/1",
            "switchport mode access",
            "switchport access vlan 10",
            "interface vlan 10",
            "ip address 192.168.10.1 255.255.255.0",
            "no shutdown",
            "end",
        ],
    )

    invalid_cmds = [
        'netsh interface ip set address name="Ethernet" static 0.0.0.0 255.255.255.0',
        "ip 127.0.0.1 255.0.0.0",
        "ip 224.0.0.5 255.255.255.0",
        "ip 192.168.10.0 255.255.255.0",
        "ip 192.168.10.255 255.255.255.0",
        "ip 192.168.10.11 255.0.255.0",
        "ip 192.168.10.11 255.255.255.254",
        "ip 192.168.10.11 255.255.255.255",
        "ip 192.168.10.11 255.255.255.0 192.168.20.1",  # gw outside subnet
    ]
    for bad in invalid_cmds:
        res = execute_pc_command(s, "PC1", bad)
        assert res.success is False, bad
        assert res.state_changed is False

    # Duplicate check vs SVI 192.168.10.1
    dup_svi = execute_pc_command(
        s,
        "PC1",
        'netsh interface ipv4 set address name="Ethernet" static 192.168.10.1 255.255.255.0',
    )
    assert dup_svi.success is False
    assert dup_svi.output == "The specified address is already in use by another device."

    # Duplicate check vs preconfigured PC2 IP on PC1
    dup_pc = execute_pc_command(s, "PC1", "ip 192.168.10.12 255.255.255.0 192.168.10.1")
    assert dup_pc.success is False
    assert dup_pc.output == "The specified address is already in use by another device."

    # Resolve ARP on PC1 -> SVI, then change PC1 address -> ARP table must clear!
    s = execute_pc_command(s, "PC1", "ping 192.168.10.1 -n 1").updated_state
    assert "192.168.10.1" in s.pcs["PC1"].arp_table
    s = execute_pc_command(
        s, "PC1", "ip 192.168.10.99 255.255.255.0 192.168.10.1"
    ).updated_state
    assert s.pcs["PC1"].arp_table == {}

    # netsh show config reflects new config; refresh clears ARP and never resets configured IP
    cfg_show = execute_pc_command(s, "PC1", "netsh interface ip show config").output
    assert "192.168.10.99" in cfg_show
    assert "192.168.10.1" in cfg_show


def test_full_solution_endpoint_passes_all_6_tasks_and_flag_requires_bundling(
    tmp_path: Path,
) -> None:
    app = create_app(
        Settings(
            labs_dir=settings.labs_dir,
            database_url=f"sqlite:///{tmp_path / 'step28_sol.db'}",
            environment="development",
            runtime_driver="simulator",
            flag_hmac_secret="step28-test-secret-32-chars-minimum",
            rate_limit_enabled=False,
        )
    )

    with TestClient(app) as client:
        sess = client.post("/api/sessions", json={"lab_id": "etherchannel-vlan-routing"}).json()
        sid = sess["session_id"]
        headers = {"X-Session-Token": sess["session_token"]}

        # Flag cannot be obtained without Po1 bundling even with VLAN 20 + Gi0/1 trunk + preconfigured PC IPs
        for sw_name, port in (("SW1", "fa0/4 - 5"), ("SW2", "fa0/1 - 3")):
            ctx: dict = {}
            for line in (
                "en",
                "conf t",
                "vlan 20",
                f"int r {port}",
                "sw mo acc",
                "sw acc vl 20",
                "int gi0/1",
                "sw tr enc dot1q",
                "sw mo tr",
                "sw tr allowed vl 20",
                "end",
            ):
                ctx = client.post(
                    f"/api/sessions/{sid}/nodes/{sw_name}/command",
                    json={"command": line, "terminal_context": ctx},
                    headers=headers,
                ).json()["terminal_context"]
        no_bundle_ping = client.post(
            f"/api/sessions/{sid}/nodes/PC7/command",
            json={"command": "ping 192.168.20.14 -n 1", "terminal_context": {}},
            headers=headers,
        ).json()
        assert no_bundle_ping["flag"] is None
        assert "task-6" not in no_bundle_ping["task_states"]["completed_task_ids"]

        # Modify PC7 IP, then reset -> must restore PC7 planned 192.168.20.17 and clear switch configs
        client.post(
            f"/api/sessions/{sid}/nodes/PC7/command",
            json={"command": "ip 192.168.20.99 255.255.255.0 192.168.20.1", "terminal_context": {}},
            headers=headers,
        )
        client.post(f"/api/sessions/{sid}/reset", headers=headers)
        init_after_reset = client.get(f"/api/sessions/{sid}/state", headers=headers).json()
        assert init_after_reset["task_states"]["completed_task_ids"] == []
        assert init_after_reset["task_states"]["total_tasks"] == 6
        assert init_after_reset["flag"] is None
        pc7_after_reset = client.post(
            f"/api/sessions/{sid}/nodes/PC7/command",
            json={"command": "ipconfig", "terminal_context": {}},
            headers=headers,
        ).json()
        assert "192.168.20.17" in "\n".join(l["text"] for l in pc7_after_reset["output_lines"])

        sol = client.get(f"/api/sessions/{sid}/solution", headers=headers).json()
        block_names = [b["device"] for b in sol["blocks"]]
        assert block_names == ["SW1", "SW2", "Verification"]
        assert "Order of operations" in (sol["summary"] or "")

        last_resp: dict = {}
        for block in sol["blocks"]:
            dev = block["device"]
            if dev == "Verification":
                continue
            ctx = {}
            for line in block["commands"].splitlines():
                cmd = line.strip()
                if not cmd:
                    continue
                r = client.post(
                    f"/api/sessions/{sid}/nodes/{dev}/command",
                    json={"command": cmd, "terminal_context": ctx},
                    headers=headers,
                )
                assert r.status_code == 200, f"{dev} -> {cmd}: {r.text}"
                last_resp = r.json()
                ctx = last_resp["terminal_context"]

        assert last_resp["task_states"]["completed_task_ids"] == [
            "task-1",
            "task-2",
            "task-3",
            "task-4",
            "task-5",
        ]
        assert last_resp["task_states"]["all_passed"] is False

        # Step 4 ping completes Task 6 and releases the flag
        final_ping = client.post(
            f"/api/sessions/{sid}/nodes/PC7/command",
            json={"command": "ping 192.168.20.14 -n 1", "terminal_context": {}},
            headers=headers,
        ).json()
        assert final_ping["task_states"]["all_passed"] is True
        assert len(final_ping["task_states"]["completed_task_ids"]) == 6
        assert final_ping["flag"] is not None
        assert client.post(
            f"/api/sessions/{sid}/flag",
            json={"flag": final_ping["flag"]},
            headers=headers,
        ).json()["valid"] is True
