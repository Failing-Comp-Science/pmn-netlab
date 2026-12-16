from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, settings
from app.main import create_app
from app.simulation.derive import channel_is_up, derive_interface, member_status
from app.simulation.state import (
    SIM_SCHEMA_VERSION,
    LabSimState,
    TerminalContext,
    dump_state,
    initial_lab_state,
    load_state,
)
from app.simulation.switch_cli import execute_switch_command


def _run_seq(
    state: LabSimState,
    node_id: str,
    commands: list[str],
    ctx: TerminalContext | None = None,
) -> tuple[LabSimState, TerminalContext, list[str]]:
    cur_state = state
    cur_ctx = ctx or TerminalContext()
    outputs: list[str] = []
    for cmd in commands:
        res = execute_switch_command(cur_state, node_id, cur_ctx, cmd)
        cur_state = res.updated_state
        cur_ctx = res.updated_terminal_context
        outputs.append(res.output)
    return cur_state, cur_ctx, outputs


# ---------------------------------------------------------------------------
# 1. Mode Transitions, Hostname/Prompts, and Do Commands
# ---------------------------------------------------------------------------


def test_mode_transitions_and_hostname_prompt_updates() -> None:
    state = initial_lab_state()
    ctx = TerminalContext()

    r1 = execute_switch_command(state, "SW1", ctx, "en")
    assert r1.prompt == "SW1#"
    assert r1.updated_terminal_context.mode == "priv"
    assert r1.configuration_changed is False

    r2 = execute_switch_command(r1.updated_state, "SW1", r1.updated_terminal_context, "conf t")
    assert r2.prompt == "SW1(config)#"
    assert r2.updated_terminal_context.mode == "config"

    r3 = execute_switch_command(
        r2.updated_state, "SW1", r2.updated_terminal_context, "hostname DistSW1"
    )
    assert r3.prompt == "DistSW1(config)#"
    assert r3.configuration_changed is True
    assert r3.updated_state.switches["SW1"].hostname == "DistSW1"

    r4 = execute_switch_command(r3.updated_state, "SW1", r3.updated_terminal_context, "vlan 10")
    assert r4.prompt == "DistSW1(config-vlan)#"
    assert r4.updated_terminal_context.vlan_id == 10

    r5 = execute_switch_command(
        r4.updated_state, "SW1", r4.updated_terminal_context, "do show vlan brief"
    )
    assert r5.prompt == "DistSW1(config-vlan)#"
    assert "10" in r5.output
    assert r5.configuration_changed is False

    r6 = execute_switch_command(
        r5.updated_state, "SW1", r5.updated_terminal_context, "interface fa0/1"
    )
    assert r6.prompt == "DistSW1(config-if)#"
    assert r6.updated_terminal_context.interfaces == ["FastEthernet0/1"]

    r7 = execute_switch_command(
        r6.updated_state, "SW1", r6.updated_terminal_context, "interface range gi0/1 - 2"
    )
    assert r7.prompt == "DistSW1(config-if-range)#"
    assert r7.updated_terminal_context.interfaces == [
        "GigabitEthernet0/1",
        "GigabitEthernet0/2",
    ]

    r8 = execute_switch_command(r7.updated_state, "SW1", r7.updated_terminal_context, "exit")
    assert r8.prompt == "DistSW1(config)#"
    assert r8.updated_terminal_context.interfaces == []

    r9 = execute_switch_command(r8.updated_state, "SW1", r8.updated_terminal_context, "end")
    assert r9.prompt == "DistSW1#"

    r10 = execute_switch_command(r9.updated_state, "SW1", r9.updated_terminal_context, "disable")
    assert r10.prompt == "DistSW1>"


# ---------------------------------------------------------------------------
# 2. Interface Aliases & Range Parsing (Atomic Validation)
# ---------------------------------------------------------------------------


def test_interface_aliases_and_range_parsing() -> None:
    state = initial_lab_state()
    state, ctx, _ = _run_seq(state, "SW1", ["enable", "configure terminal"])

    for alias, expected in [
        ("interface FastEthernet0/1", ["FastEthernet0/1"]),
        ("interface fa0/2", ["FastEthernet0/2"]),
        ("int fa 0/3", ["FastEthernet0/3"]),
        ("interface GigabitEthernet0/1", ["GigabitEthernet0/1"]),
        ("int gi0/2", ["GigabitEthernet0/2"]),
        ("interface port-channel 1", ["Port-channel1"]),
        ("int po1", ["Port-channel1"]),
        ("interface vlan 10", ["Vlan10"]),
        ("int vl 20", ["Vlan20"]),
    ]:
        res = execute_switch_command(state, "SW1", ctx, alias)
        assert res.updated_terminal_context.interfaces == expected
        assert res.updated_terminal_context.mode == "config_if"
        state = res.updated_state

    # Range variants
    for rng_cmd, expected in [
        ("interface range fa0/1 - 3", ["FastEthernet0/1", "FastEthernet0/2", "FastEthernet0/3"]),
        ("interface range fa0/4-5", ["FastEthernet0/4", "FastEthernet0/5"]),
        ("int range gi0/1 - 2", ["GigabitEthernet0/1", "GigabitEthernet0/2"]),
        (
            "interface range fa0/1 - 2, fa0/5",
            ["FastEthernet0/1", "FastEthernet0/2", "FastEthernet0/5"],
        ),
    ]:
        res = execute_switch_command(state, "SW1", ctx, rng_cmd)
        assert res.updated_terminal_context.interfaces == expected
        assert res.updated_terminal_context.mode == "config_if_range"

    # Malformed or out-of-bounds ranges must NOT change mode or mutate state
    before_json = dump_state(state)
    for bad_range in [
        "interface range fa0/1 - 9",
        "interface range fa0/3 - 1",
        "interface range gi0/1 - 3",
        "interface range po1",
        "interface range fa0/1,",
    ]:
        res = execute_switch_command(state, "SW1", ctx, bad_range)
        assert "%" in res.output
        assert res.updated_terminal_context == ctx
        assert dump_state(res.updated_state) == before_json

    # Malformed command inside range mode must not partly modify interfaces
    state, range_ctx, _ = _run_seq(state, "SW1", ["interface range fa0/1 - 3"], ctx)
    bad_in_range = execute_switch_command(
        state, "SW1", range_ctx, "switchport access vlan 9999"
    )
    assert bad_in_range.configuration_changed is False
    for port in ("FastEthernet0/1", "FastEthernet0/2", "FastEthernet0/3"):
        assert bad_in_range.updated_state.switches["SW1"].interfaces[port].access_vlan is None


# ---------------------------------------------------------------------------
# 3. VLANs, Access Assignment, Allowed VLAN List, SVI & Validation
# ---------------------------------------------------------------------------


def test_vlan_creation_assignment_removal_and_allowed_vlan_operations() -> None:
    state = initial_lab_state()
    state, ctx, _ = _run_seq(
        state,
        "SW1",
        [
            "enable",
            "conf t",
            "vlan 10",
            "name SALES",
            "vlan 20",
            "name ENGINEERING",
            "exit",
            "interface range fa0/1 - 3",
            "switchport mode access",
            "switchport access vlan 10",
            "spanning-tree portfast",
            "exit",
        ],
    )
    sw1 = state.switches["SW1"]
    assert sw1.vlans[10].name == "SALES"
    assert sw1.vlans[20].name == "ENGINEERING"
    for p in ("FastEthernet0/1", "FastEthernet0/2", "FastEthernet0/3"):
        assert sw1.interfaces[p].access_vlan == 10
        assert sw1.interfaces[p].portfast is True

    # Allowed VLAN replacement / add / remove / restore default
    state, ctx, _ = _run_seq(
        state,
        "SW1",
        [
            "interface gi0/1",
            "switchport trunk encapsulation dot1q",
            "switchport mode trunk",
            "switchport trunk allowed vlan 10",
        ],
        ctx,
    )
    assert state.switches["SW1"].interfaces["GigabitEthernet0/1"].allowed_vlans == [10]

    state, ctx, _ = _run_seq(
        state, "SW1", ["switchport trunk allowed vlan add 20,30"], ctx
    )
    assert state.switches["SW1"].interfaces["GigabitEthernet0/1"].allowed_vlans == [
        10,
        20,
        30,
    ]

    state, ctx, _ = _run_seq(
        state, "SW1", ["switchport trunk allowed vlan remove 30"], ctx
    )
    assert state.switches["SW1"].interfaces["GigabitEthernet0/1"].allowed_vlans == [10, 20]

    state, ctx, _ = _run_seq(
        state, "SW1", ["no switchport trunk allowed vlan"], ctx
    )
    assert state.switches["SW1"].interfaces["GigabitEthernet0/1"].allowed_vlans is None

    # Clear access VLAN (unassign) and delete VLAN 20
    state, ctx, _ = _run_seq(
        state,
        "SW1",
        [
            "interface fa0/1",
            "no switchport access vlan",
            "no spanning-tree portfast",
            "exit",
            "no vlan 20",
        ],
        ctx,
    )
    assert state.switches["SW1"].interfaces["FastEthernet0/1"].access_vlan is None
    assert state.switches["SW1"].interfaces["FastEthernet0/1"].portfast is False
    assert 20 not in state.switches["SW1"].vlans

    # Cannot delete VLAN 1
    res_del1 = execute_switch_command(state, "SW1", ctx, "no vlan 1")
    assert res_del1.configuration_changed is False
    assert 1 in res_del1.updated_state.switches["SW1"].vlans


def test_svi_addressing_and_invalid_masks_vlans_and_wrong_context() -> None:
    state = initial_lab_state()
    state, ctx, _ = _run_seq(state, "SW1", ["enable", "conf t", "vlan 10", "exit"])

    # Reject ip address on L2 physical switchport
    state, l2_ctx, _ = _run_seq(state, "SW1", ["interface fa0/1"], ctx)
    bad_l2 = execute_switch_command(
        state, "SW1", l2_ctx, "ip address 192.168.10.1 255.255.255.0"
    )
    assert bad_l2.configuration_changed is False
    assert "only supported on SVI" in bad_l2.output

    # Configure SVI Vlan10
    state, svi_ctx, _ = _run_seq(
        state,
        "SW1",
        [
            "interface vlan 10",
            "ip address 192.168.10.1 255.255.255.0",
            "no shutdown",
        ],
        ctx,
    )
    assert state.switches["SW1"].svis[10].ipv4 == "192.168.10.1"
    assert state.switches["SW1"].svis[10].prefix_len == 24
    assert state.switches["SW1"].svis[10].admin_up is True

    # Invalid masks / host addresses / VLAN IDs leave state untouched
    before = dump_state(state)
    for bad_cmd in [
        "ip address 192.168.10.1 255.0.255.0",
        "ip address 192.168.10.0 255.255.255.0",
        "ip address 192.168.10.255 255.255.255.0",
        "ip address 127.0.0.1 255.255.255.0",
        "ip address 192.168.10.1 255.255.255.255",
        "ip address 999.1.1.1 255.255.255.0",
    ]:
        res = execute_switch_command(state, "SW1", svi_ctx, bad_cmd)
        assert res.configuration_changed is False
        assert dump_state(res.updated_state) == before

    # Invalid VLAN IDs in global config
    for bad_vlan in ["vlan 0", "vlan 4095", "vlan abc", "vlan 1002"]:
        res = execute_switch_command(state, "SW1", ctx, bad_vlan)
        assert res.configuration_changed is False
        assert dump_state(res.updated_state) == before

    # Clear SVI address
    state, svi_ctx, _ = _run_seq(state, "SW1", ["no ip address"], svi_ctx)
    assert state.switches["SW1"].svis[10].ipv4 is None


# ---------------------------------------------------------------------------
# 4. LACP EtherChannel Rules, Contradictions, Shutdown & Show Derivation
# ---------------------------------------------------------------------------


def test_lacp_active_passive_compatibility_and_passive_passive_failure() -> None:
    # Passive/passive MUST NOT bundle
    state = initial_lab_state()
    for node in ("SW1", "SW2"):
        state, _, _ = _run_seq(
            state,
            node,
            [
                "enable",
                "conf t",
                "interface range gi0/1 - 2",
                "channel-group 1 mode passive",
                "exit",
                "interface po1",
                "switchport trunk encapsulation dot1q",
                "switchport mode trunk",
                "end",
            ],
        )
    assert member_status(state, "SW1", "GigabitEthernet0/1") == "waiting"
    assert channel_is_up(state, "SW1", 1) is False

    res_eth = execute_switch_command(
        state, "SW1", TerminalContext(mode="priv"), "show etherchannel summary"
    )
    assert "Po1(SD)" in res_eth.output
    assert "Gi0/1(w)" in res_eth.output

    # Show interfaces trunk must NOT report Po1 trunking when not bundled
    res_trunk = execute_switch_command(
        state, "SW1", TerminalContext(mode="priv"), "show interfaces trunk"
    )
    assert "trunking" not in res_trunk.output

    # Switching SW1 to active forms active/passive bundle
    state, _, _ = _run_seq(
        state,
        "SW1",
        [
            "enable",
            "conf t",
            "interface range gi0/1 - 2",
            "channel-group 1 mode active",
            "end",
        ],
    )
    assert member_status(state, "SW1", "GigabitEthernet0/1") == "bundled"
    assert member_status(state, "SW2", "GigabitEthernet0/1") == "bundled"
    assert channel_is_up(state, "SW1", 1) is True

    res_eth_up = execute_switch_command(
        state, "SW1", TerminalContext(mode="priv"), "show etherchannel summary"
    )
    assert "1      Po1(SU)       LACP" in res_eth_up.output
    assert "Gi0/1(P)" in res_eth_up.output
    assert "Gi0/2(P)" in res_eth_up.output


def test_incompatible_member_contradiction_shutdown_and_removal() -> None:
    state = initial_lab_state()
    # Configure SW1 and SW2 with active/active trunk Po1
    for node in ("SW1", "SW2"):
        state, _, _ = _run_seq(
            state,
            node,
            [
                "enable",
                "conf t",
                "vlan 10",
                "vlan 20",
                "exit",
                "interface range gi0/1 - 2",
                "channel-group 1 mode active",
                "interface po1",
                "switchport trunk encapsulation dot1q",
                "switchport mode trunk",
                "switchport trunk allowed vlan 10,20",
                "end",
            ],
        )

    # Direct L2 edit on grouped Gi0/2 that contradicts Po1 MUST be rejected cleanly
    res_reject = execute_switch_command(
        state,
        "SW1",
        TerminalContext(
            mode="config_if",
            interfaces=["GigabitEthernet0/2"],
            interface_kind="physical",
        ),
        "switchport mode access",
    )
    assert res_reject.configuration_changed is False
    assert (
        "Layer-2 settings on a channel-group member are inherited from Port-channel 1"
        in res_reject.output
    )
    assert state.switches["SW1"].interfaces["GigabitEthernet0/2"].mode == "trunk"

    # Simulated peer-group inconsistency marks Gi0/2 suspended (s) while Gi0/1 remains bundled (P)
    mismatched = state.model_copy(deep=True)
    mismatched.switches["SW1"].interfaces["GigabitEthernet0/2"].mode = "access"
    assert member_status(mismatched, "SW1", "GigabitEthernet0/1") == "bundled"
    assert member_status(mismatched, "SW1", "GigabitEthernet0/2") == "suspended"

    res_eth = execute_switch_command(
        mismatched, "SW1", TerminalContext(mode="priv"), "show etherchannel summary"
    )
    assert "Gi0/1(P)" in res_eth.output
    assert "Gi0/2(s)" in res_eth.output

    # Shutdown Gi0/1 takes Po1 down (when Gi0/2 is suspended)
    mismatched, _, _ = _run_seq(
        mismatched,
        "SW1",
        ["enable", "conf t", "interface gi0/1", "shutdown", "end"],
    )
    assert member_status(mismatched, "SW1", "GigabitEthernet0/1") == "admin_down"
    assert channel_is_up(mismatched, "SW1", 1) is False
    res_trunk = execute_switch_command(
        mismatched, "SW1", TerminalContext(mode="priv"), "show interfaces trunk"
    )
    assert res_trunk.output == ""

    # Remove Gi0/2 from channel-group 1 and bring Gi0/1 back up
    mismatched, _, _ = _run_seq(
        mismatched,
        "SW1",
        [
            "enable",
            "conf t",
            "interface gi0/2",
            "no channel-group 1",
            "interface gi0/1",
            "no shutdown",
            "end",
        ],
    )
    assert mismatched.switches["SW1"].interfaces["GigabitEthernet0/2"].channel_group is None
    assert "GigabitEthernet0/2" not in mismatched.switches["SW1"].port_channels[1].members
    assert member_status(mismatched, "SW1", "GigabitEthernet0/1") == "bundled"


# ---------------------------------------------------------------------------
# 5. Equivalent Command Ordering (Members-First vs Port-Channel-Afterward)
# ---------------------------------------------------------------------------


def test_equivalent_valid_command_ordering() -> None:
    # Workflow A: channel-group first, configure trunk on Po1 afterward
    s_a = initial_lab_state()
    for node in ("SW1", "SW2"):
        s_a, _, _ = _run_seq(
            s_a,
            node,
            [
                "enable",
                "conf t",
                "vlan 10",
                "vlan 20",
                "exit",
                "interface range gi0/1 - 2",
                "channel-group 1 mode active",
                "interface po1",
                "switchport trunk encapsulation dot1q",
                "switchport mode trunk",
                "switchport trunk allowed vlan 10,20",
                "end",
            ],
        )

    # Workflow B: configure members with trunk & allowed vlans first, then channel-group
    s_b = initial_lab_state()
    for node in ("SW1", "SW2"):
        s_b, _, _ = _run_seq(
            s_b,
            node,
            [
                "enable",
                "conf t",
                "vlan 20",
                "vlan 10",
                "exit",
                "interface range gi0/1 - 2",
                "switchport mode trunk",
                "switchport trunk allowed vlan 10,20",
                "channel-group 1 mode active",
                "end",
            ],
        )

    assert derive_interface(s_a, "SW1", "GigabitEthernet0/1") == derive_interface(
        s_b, "SW1", "GigabitEthernet0/1"
    )
    assert channel_is_up(s_a, "SW1", 1) is True
    assert channel_is_up(s_b, "SW1", 1) is True


# ---------------------------------------------------------------------------
# 6. Startup Snapshot Isolation, Unsupported Commands, Independent Contexts & Serialization
# ---------------------------------------------------------------------------


def test_startup_snapshot_isolation_and_unsupported_commands() -> None:
    state = initial_lab_state()
    state, _, _ = _run_seq(
        state,
        "SW1",
        ["enable", "conf t", "vlan 10", "name SALES", "end", "write memory"],
    )
    assert "SW1" in state.startup_configs
    assert "name SALES" in state.startup_configs["SW1"]

    # Mutate running config after saving; startup-config must stay isolated
    state, _, _ = _run_seq(
        state,
        "SW1",
        ["enable", "conf t", "hostname ChangedSW1", "vlan 30", "name GUEST", "end"],
    )
    run_out = execute_switch_command(
        state, "SW1", TerminalContext(mode="priv"), "show run"
    ).output
    start_out = execute_switch_command(
        state, "SW1", TerminalContext(mode="priv"), "show start"
    ).output
    assert "hostname ChangedSW1" in run_out
    assert "name GUEST" in run_out
    assert "hostname SW1" in start_out
    assert "name GUEST" not in start_out

    # Unsupported commands and unimplemented show commands leave state intact
    snap_before = dump_state(state)
    priv_ctx = TerminalContext(mode="priv")
    for cmd in ["bogus command", "show ip route", "router ospf 1", "reload"]:
        res = execute_switch_command(state, "SW1", priv_ctx, cmd)
        assert res.configuration_changed is False
        assert dump_state(res.updated_state) == snap_before


def test_independent_terminal_contexts_and_state_roundtrip() -> None:
    state = initial_lab_state()
    ctx_a = TerminalContext()
    ctx_b = TerminalContext()

    res_a = execute_switch_command(state, "SW1", ctx_a, "enable")
    ctx_a = res_a.updated_terminal_context
    res_a = execute_switch_command(state, "SW1", ctx_a, "conf t")
    ctx_a = res_a.updated_terminal_context
    res_a = execute_switch_command(state, "SW1", ctx_a, "interface fa0/1")
    ctx_a = res_a.updated_terminal_context
    state = res_a.updated_state

    # Terminal B is still in user EXEC on SW1 and enters its own context
    assert ctx_b.mode == "user"
    res_b = execute_switch_command(state, "SW1", ctx_b, "enable")
    ctx_b = res_b.updated_terminal_context
    assert ctx_b.mode == "priv"
    assert ctx_a.mode == "config_if"
    assert ctx_a.interfaces == ["FastEthernet0/1"]

    # Serialization round-trip
    raw = dump_state(state)
    reloaded = load_state(raw)
    assert reloaded == state
    assert reloaded.schema_version == SIM_SCHEMA_VERSION

    bad_payload = json.loads(raw)
    bad_payload["schema_version"] = 999
    with pytest.raises(Exception, match="Unsupported simulator schema version"):
        load_state(json.dumps(bad_payload))


# ---------------------------------------------------------------------------
# 7. Full Copyable Solution Sequence Verification
# ---------------------------------------------------------------------------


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
    "copy running-config startup-config",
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
    "write memory",
]


def test_full_sw1_and_sw2_solution_sequence() -> None:
    state = initial_lab_state()
    state, sw1_ctx, _ = _run_seq(state, "SW1", SW1_SOLUTION)
    state, sw2_ctx, _ = _run_seq(state, "SW2", SW2_SOLUTION)

    assert sw1_ctx.mode == "priv"
    assert sw2_ctx.mode == "priv"

    sw1 = state.switches["SW1"]
    sw2 = state.switches["SW2"]

    assert sw1.ip_routing is True
    assert sw2.ip_routing is False
    assert sw1.svis[10].ipv4 == "192.168.10.1"
    assert sw1.svis[10].admin_up is True
    assert sw1.svis[20].ipv4 == "192.168.20.1"
    assert sw1.svis[20].admin_up is True

    for port in ("FastEthernet0/1", "FastEthernet0/2", "FastEthernet0/3"):
        assert sw1.interfaces[port].access_vlan == 10
        assert sw2.interfaces[port].access_vlan == 20
    for port in ("FastEthernet0/4", "FastEthernet0/5"):
        assert sw1.interfaces[port].access_vlan == 20

    assert channel_is_up(state, "SW1", 1) is True
    assert channel_is_up(state, "SW2", 1) is True

    # Derived show outputs match target state
    sw1_eth = execute_switch_command(
        state, "SW1", sw1_ctx, "show etherchannel summary"
    ).output
    assert "1      Po1(SU)       LACP        Gi0/1(P)   Gi0/2(P)" in sw1_eth

    sw1_trunk = execute_switch_command(
        state, "SW1", sw1_ctx, "show interfaces trunk"
    ).output
    assert "Po1         on               802.1q         trunking      1" in sw1_trunk
    assert "Po1         10,20" in sw1_trunk

    sw1_ip = execute_switch_command(
        state, "SW1", sw1_ctx, "show ip interface brief"
    ).output
    assert "Vlan10                 192.168.10.1    YES manual up                    up" in sw1_ip
    assert "Vlan20                 192.168.20.1    YES manual up                    up" in sw1_ip

    sw2_vlan = execute_switch_command(
        state, "SW2", sw2_ctx, "sh vlan brief"
    ).output
    assert "10   SALES                            active" in sw2_vlan
    assert "20   ENGINEERING                      active" in sw2_vlan

    assert "SW1" in state.startup_configs
    assert "SW2" in state.startup_configs


# ---------------------------------------------------------------------------
# 8. Simulator API, WebSocket Console Isolation, Persistence & Expiry
# ---------------------------------------------------------------------------


def test_simulator_http_terminals_persist_and_isolate_context(
    tmp_path: Path,
) -> None:
    test_settings = Settings(
        labs_dir=settings.labs_dir,
        database_url=f"sqlite:///{tmp_path / 'sim.db'}",
        environment="development",
        runtime_driver="simulator",
        cors_origins=["https://netlab.example.com"],
        rate_limit_enabled=False,
    )
    app = create_app(test_settings)

    with TestClient(app) as client:
        res = client.post(
            "/api/sessions", json={"lab_id": "etherchannel-vlan-routing"}
        )
        assert res.status_code == 201
        data = res.json()
        sid = data["session_id"]
        assert data["driver"] == "simulator"
        assert data["is_real_emulation"] is False

        def run_cmd(node: str, ctx: dict, cmd: str) -> dict:
            r = client.post(
                f"/api/sessions/{sid}/nodes/{node}/command",
                json={"command": cmd, "terminal_context": ctx},
            )
            assert r.status_code == 200, r.text
            return r.json()

        # Two independent browser terminal contexts targeting SW1
        ctx1: dict = {}
        ctx2: dict = {}

        # Terminal 1 enters interface Fa0/1 config mode
        for cmd, expect_prompt in (
            ("enable", "SW1# "),
            ("conf t", "SW1(config)# "),
            ("interface fa0/1", "SW1(config-if)# "),
        ):
            out1 = run_cmd("SW1", ctx1, cmd)
            assert out1["prompt"] == expect_prompt
            ctx1 = out1["terminal_context"]

        # Terminal 2 creates VLAN 10 without disrupting Terminal 1's mode
        for cmd, expect_prompt in (
            ("enable", "SW1# "),
            ("conf t", "SW1(config)# "),
            ("vlan 10", "SW1(config-vlan)# "),
            ("name SALES", "SW1(config-vlan)# "),
            ("end", "SW1# "),
        ):
            out2 = run_cmd("SW1", ctx2, cmd)
            assert out2["prompt"] == expect_prompt
            ctx2 = out2["terminal_context"]

        # Terminal 1 is STILL in SW1(config-if)# on Fa0/1 and applies mode access + VLAN 10
        ctx1 = run_cmd("SW1", ctx1, "switchport mode access")["terminal_context"]
        apply_res = run_cmd("SW1", ctx1, "switchport access vlan 10")
        assert apply_res["prompt"] == "SW1(config-if)# "
        ctx1 = apply_res["terminal_context"]

        # Terminal 2 sees the persisted change in show vlan brief
        show_res = run_cmd("SW1", ctx2, "show vlan brief")
        show_text = "\n".join(line["text"] for line in show_res["output_lines"])
        assert "SALES" in show_text
        assert "Fa0/1" in show_text

        # Reset restores initial state without extending expires_at
        reset_res = client.post(f"/api/sessions/{sid}/reset")
        assert reset_res.status_code == 200
        assert reset_res.json()["expires_at"] == data["expires_at"]

        after_reset = run_cmd("SW1", {}, "show vlan brief")
        reset_text = "\n".join(line["text"] for line in after_reset["output_lines"])
        assert "SALES" not in reset_text
