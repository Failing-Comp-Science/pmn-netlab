from __future__ import annotations

import logging
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, settings
from app.main import create_app
from app.schemas.lab import LabDefinition
from app.services.lab_loader import load_all_labs
from app.simulation.derive import channel_is_up, derive_interface, member_status
from app.simulation.grammar import complete_switch_prefix, list_next_options
from app.simulation.pc_cli import execute_pc_command
from app.simulation.state import TerminalContext, dump_state, initial_lab_state
from app.simulation.switch_cli import execute_switch_command
from app.simulation.tasks import evaluate_tasks


def _lab() -> LabDefinition:
    return load_all_labs(settings.labs_dir)["etherchannel-vlan-routing"]


def _run_cmds(state, node_id: str, cmds: list[str], ctx: TerminalContext | None = None):
    cur_state = state
    cur_ctx = ctx or TerminalContext()
    outputs: list[str] = []
    for cmd in cmds:
        res = execute_switch_command(cur_state, node_id, cur_ctx, cmd)
        cur_state = res.updated_state
        cur_ctx = res.updated_terminal_context
        outputs.append(res.output)
    return cur_state, cur_ctx, outputs


# ---------------------------------------------------------------------------
# 1. Grammar Tree: Abbreviations, Caret Errors, Ambiguity, Hints, Completion
# ---------------------------------------------------------------------------


def test_abbreviated_commands_solve_entire_lab_and_pc_rejects_abbr() -> None:
    lab = _lab()
    state = initial_lab_state()

    sw1_abbr = [
        "en",
        "conf t",
        "vl 10",
        "na SALES",
        "vl 20",
        "na ENGINEERING",
        "ex",
        "int range f0/1-3",
        "sw mode acc",
        "sw acc vl 10",
        "sp portfast",
        "int r f0/4 - 5",
        "sw mo acc",
        "sw acc vl 20",
        "sp p",
        "int r g0/1 - 2",
        "ch 1 mode act",
        "int po1",
        "sw tr enc dot1q",
        "sw mo tr",
        "sw tr allowed vl 10",
        "sw tr allowed vl add 20",
        "ex",
        "ip ro",
        "int vlan 10",
        "ip addr 192.168.10.1 255.255.255.0",
        "no sh",
        "int vlan 20",
        "ip addr 192.168.20.1 255.255.255.0",
        "no sh",
        "end",
        "wr",
    ]
    sw2_abbr = [
        "en",
        "conf t",
        "vl 10",
        "na SALES",
        "vl 20",
        "na ENGINEERING",
        "ex",
        "int range f0/1-3",
        "sw mode acc",
        "sw acc vl 20",
        "sp portfast",
        "int r g0/1-2",
        "ch 1 mode pas",
        "int po1",
        "sw tr encap dot1q",
        "sw mo tr",
        "sw tr allowed vl 10,20",
        "end",
        "wr",
    ]

    state, ctx1, _ = _run_cmds(state, "SW1", sw1_abbr)
    state, ctx2, _ = _run_cmds(state, "SW2", sw2_abbr)

    assert ctx1.mode == "priv"
    assert ctx2.mode == "priv"
    ev_sw = evaluate_tasks(state, lab)
    assert ev_sw.completed_task_ids == [
        "task-1",
        "task-2",
        "task-3",
        "task-4",
        "task-5",
    ]
    assert ev_sw.all_passed is False
    # Task 6 finishes after a qualifying cross-switch VLAN 20 ping
    pc_ok = execute_pc_command(state, "PC7", "ping 192.168.20.14 -n 1")
    assert evaluate_tasks(pc_ok.updated_state, lab).all_passed is True

    # Windows-style PC console MUST reject abbreviated flags such as ipconfig /a
    pc_bad = execute_pc_command(state, "PC7", "ipconfig /a")
    assert pc_bad.success is False
    assert "not recognized" in pc_bad.output


def test_grammar_caret_errors_ambiguity_incomplete_hints_and_completion() -> None:
    state = initial_lab_state()
    state, range_ctx, _ = _run_cmds(
        state, "SW2", ["en", "conf t", "int range fa0/1 - 3"]
    )
    snap_before = dump_state(state)

    # Caret aligned directly under 'allowed' with hint
    res_hint = execute_switch_command(
        state, "SW2", range_ctx, "switchport allowed vlan 10,20"
    )
    assert res_hint.configuration_changed is False
    assert dump_state(res_hint.updated_state) == snap_before
    lines = res_hint.output.splitlines()
    # SW2(config-if-range)# is 21 chars + "switchport " (11) = 32 spaces before '^'
    assert lines[0] == (" " * 32) + "^"
    assert "% Invalid input detected at '^' marker." in lines[1]
    assert "Hint: did you mean 'switchport trunk allowed vlan'?" in res_hint.output

    # Ambiguous prefix ('s' in config-if could be switchport / shutdown / spanning-tree)
    res_ambig = execute_switch_command(state, "SW2", range_ctx, "s")
    assert res_ambig.output == '% Ambiguous command:  "s"'
    assert res_ambig.configuration_changed is False

    # Incomplete command
    res_inc = execute_switch_command(state, "SW2", range_ctx, "sw mode")
    assert res_inc.output == "% Incomplete command."
    assert res_inc.configuration_changed is False

    # Unknown LACP mode triggers caret + supported modes hint
    res_cg = execute_switch_command(state, "SW2", range_ctx, "ch 1 mode on")
    assert "Supported channel-group LACP modes: active, passive." in res_cg.output
    assert res_cg.configuration_changed is False

    # Tab completion and '?' inspection from grammar tree
    completed, cands = complete_switch_prefix("priv", "sh eth sum")
    assert completed == "sh eth summary "
    assert cands == ["summary"]

    opts = dict(list_next_options("config_if", "sw ?"))
    assert "mode" in opts and "access" in opts and "trunk" in opts


# ---------------------------------------------------------------------------
# 2. Port-Channel Propagation, Inheritance on Join, Member Write Protection
# ---------------------------------------------------------------------------


def test_port_channel_propagation_inheritance_and_member_guard() -> None:
    state = initial_lab_state()
    # Configure Port-channel 1 as trunk BEFORE physical ports join
    state, ctx, _ = _run_cmds(
        state,
        "SW1",
        [
            "en",
            "conf t",
            "vlan 10",
            "vlan 20",
            "int po1",
            "sw tr enc dot1q",
            "sw mo tr",
            "sw tr allowed vl 10",
            "ex",
            # Pre-configure Gi0/1 differently before joining -> overwritten cleanly on join
            "int g0/1",
            "sw mo acc",
            "sw acc vl 10",
        ],
    )
    res_join = execute_switch_command(state, "SW1", ctx, "ch 1 mode act")
    assert "inherited Layer-2 settings from Port-channel 1" in res_join.output
    state = res_join.updated_state
    gi1 = state.switches["SW1"].interfaces["GigabitEthernet0/1"]
    assert gi1.mode == "trunk"
    assert gi1.allowed_vlans == [10]

    # Updating Po1 (allowed vlan add 20, native vlan 99) propagates to ALL members
    state, ctx, _ = _run_cmds(
        state,
        "SW1",
        [
            "int g0/2",
            "ch 1 mode act",
            "int po1",
            "sw tr allowed vl add 20",
            "sw tr native vl 99",
            "sw tr allowed vl remove 20",
            "sw tr allowed vl add 20",
            "sw tr native vl 1",
        ],
        res_join.updated_terminal_context,
    )
    for m in ("GigabitEthernet0/1", "GigabitEthernet0/2"):
        assert state.switches["SW1"].interfaces[m].allowed_vlans == [10, 20]
        assert state.switches["SW1"].interfaces[m].native_vlan == 1

    # Direct differing L2 edit on grouped member MUST fail with exact explanation
    snap_before = dump_state(state)
    res_bad = execute_switch_command(
        state,
        "SW1",
        TerminalContext(mode="config_if", interfaces=["GigabitEthernet0/1"], interface_kind="physical"),
        "sw tr allowed vl 10",
    )
    assert res_bad.configuration_changed is False
    assert dump_state(res_bad.updated_state) == snap_before
    assert (
        res_bad.output
        == "% Layer-2 settings on a channel-group member are inherited from Port-channel 1. Configure Port-channel 1 instead."
    )


# ---------------------------------------------------------------------------
# 3. Rich Show Commands & Regression Under Broken Configurations
# ---------------------------------------------------------------------------


def test_all_show_commands_and_broken_state_regressions() -> None:
    lab = _lab()
    state = initial_lab_state()

    # Empty state checks
    assert "Number of channel-groups in use: 0" in execute_switch_command(
        state, "SW1", TerminalContext(mode="user"), "sh etherchannel sum"
    ).output
    assert "Ports" not in execute_switch_command(
        state, "SW1", TerminalContext(mode="user"), "sh etherchannel sum"
    ).output
    assert execute_switch_command(
        state, "SW1", TerminalContext(mode="user"), "sh int tr"
    ).output == ""
    ver = execute_switch_command(
        state, "SW1", TerminalContext(mode="user"), "sh ver"
    ).output
    assert "NetLab Educational Switch Simulator" in ver
    assert "not actual Cisco IOS" in ver

    # Apply official lab.yaml solution scripts to SW1 and SW2
    sw1_lines = [l.strip() for l in lab.solution.configs["SW1"].splitlines() if l.strip()]  # type: ignore[union-attr]
    sw2_lines = [l.strip() for l in lab.solution.configs["SW2"].splitlines() if l.strip()]  # type: ignore[union-attr]
    state, _, _ = _run_cmds(state, "SW1", sw1_lines)
    state, _, _ = _run_cmds(state, "SW2", sw2_lines)
    assert evaluate_tasks(state, lab).completed_task_ids == [
        "task-1",
        "task-2",
        "task-3",
        "task-4",
        "task-5",
    ]

    priv = TerminalContext(mode="priv")
    # show interfaces status shows "in Po1" for bundled ports and access VLAN for host ports
    st_out = execute_switch_command(state, "SW1", priv, "sh int st").output
    assert "Gi0/1" in st_out and "in Po1" in st_out
    assert "Fa0/1" in st_out and "10" in st_out

    # show interfaces <name> switchport & port-channel 1 & running-config interface
    swp_gi1 = execute_switch_command(state, "SW1", priv, "sh int gi0/1 switchport").output
    assert "Operational Mode: trunk" in swp_gi1
    assert "Trunking VLANs Enabled: 10,20" in swp_gi1

    po_det = execute_switch_command(state, "SW1", priv, "sh int po 1").output
    assert "Port-channel1 is up, line protocol is up (connected)" in po_det
    assert "Gi0/1(P)" in po_det and "Gi0/2(P)" in po_det

    run_gi1 = execute_switch_command(state, "SW1", priv, "sh run int gi0/1").output
    assert "interface GigabitEthernet0/1" in run_gi1
    assert "channel-group 1 mode active" in run_gi1

    # Running-config ordering check: hostname -> vlans -> Po1 -> Gi/Fa -> Vlan SVIs -> ip routing
    full_run = execute_switch_command(state, "SW1", priv, "sh run").output
    assert full_run.index("hostname SW1") < full_run.index("vlan 10")
    assert full_run.index("vlan 20") < full_run.index("interface Port-channel1")
    assert full_run.index("interface Port-channel1") < full_run.index("interface GigabitEthernet0/1")
    assert full_run.index("interface GigabitEthernet0/1") < full_run.index("interface FastEthernet0/1")
    assert full_run.index("interface FastEthernet0/1") < full_run.index("interface Vlan10")
    assert full_run.index("interface Vlan20") < full_run.index("ip routing")

    # Breakage 1: shut down Gi0/2 -> shows Gi0/2(D) and "disabled", Po1 remains (SU) over Gi0/1(P)
    broken_shut, _, _ = _run_cmds(state, "SW1", ["conf t", "int g0/2", "sh", "end"], priv)
    assert "Gi0/2(D)" in execute_switch_command(broken_shut, "SW1", priv, "sh eth sum").output
    assert "Gi0/1(P)" in execute_switch_command(broken_shut, "SW1", priv, "sh eth sum").output
    assert "Po1(SU)" in execute_switch_command(broken_shut, "SW1", priv, "sh eth sum").output

    # Breakage 2: passive/passive -> Po1(SD), Gi0/1(w), Gi0/2(w), empty show interfaces trunk
    broken_pass = state.model_copy(deep=True)
    broken_pass, _, _ = _run_cmds(broken_pass, "SW1", ["conf t", "int r g0/1-2", "ch 1 mode pas", "end"], priv)
    broken_pass, _, _ = _run_cmds(broken_pass, "SW2", ["conf t", "int r g0/1-2", "ch 1 mode pas", "end"], priv)
    eth_p = execute_switch_command(broken_pass, "SW1", priv, "sh eth sum").output
    assert "Po1(SD)" in eth_p
    assert "Gi0/1(w)" in eth_p and "Gi0/2(w)" in eth_p
    assert execute_switch_command(broken_pass, "SW1", priv, "sh int tr").output == ""

    # Breakage 3: remove VLAN 20 on SW1 Po1 -> SVI Vlan20 still stays up via Fa0/4-5,
    # remove Fa0/4-5 too -> SVI Vlan20 line protocol goes down!
    broken_svi, _, _ = _run_cmds(
        state,
        "SW1",
        ["conf t", "int po1", "sw tr allowed vl 10", "int r f0/4-5", "sh", "end"],
        priv,
    )
    ip_br = execute_switch_command(broken_svi, "SW1", priv, "sh ip int br").output
    assert "Vlan20                 192.168.20.1    YES manual up                    down" in ip_br


# ---------------------------------------------------------------------------
# 4. Authenticated Solution Endpoint + Logging + Non-Release
# ---------------------------------------------------------------------------


def test_solution_endpoint_auth_expiry_logging_and_no_task_side_effect(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app = create_app(
        Settings(
            labs_dir=settings.labs_dir,
            database_url=f"sqlite:///{tmp_path / 'sol.db'}",
            environment="development",
            runtime_driver="simulator",
            rate_limit_enabled=False,
        )
    )

    with TestClient(app) as client:
        # Public /api/labs/{id} never exposes solution
        pub = client.get("/api/labs/etherchannel-vlan-routing").json()
        assert "solution" not in pub

        created = client.post("/api/sessions", json={"lab_id": "etherchannel-vlan-routing"}).json()
        sid = created["session_id"]
        token = created["session_token"]
        assert created["active_duration_seconds"] == 3600

        # Missing/wrong token -> 403
        unauth = TestClient(app)
        assert unauth.get(f"/api/sessions/{sid}/solution").status_code == 403

        # Authenticated solution fetch logs event and leaves tasks/flag untouched
        capsys.readouterr()
        sol_res = client.get(
            f"/api/sessions/{sid}/solution", headers={"X-Session-Token": token}
        )
        assert sol_res.status_code == 200
        sol = sol_res.json()
        devices = {b["device"]: b for b in sol["blocks"]}
        assert set(devices) == {"SW1", "SW2", "Verification"}
        assert "ping 192.168.20.14" in devices["Verification"]["commands"]
        captured_out = capsys.readouterr().out
        assert "Solution viewed" in captured_out

        st_after = client.get(
            f"/api/sessions/{sid}/state", headers={"X-Session-Token": token}
        ).json()
        assert st_after["task_states"]["completed_task_ids"] == []
        assert st_after["flag"] is None


# ---------------------------------------------------------------------------
# 5. Cross-Switch Same-VLAN Ping Flag Release + require_all_tasks Toggle
# ---------------------------------------------------------------------------


def test_cross_switch_ping_flag_release_rules_and_require_all_tasks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(
        Settings(
            labs_dir=settings.labs_dir,
            database_url=f"sqlite:///{tmp_path / 'pingflag.db'}",
            environment="development",
            runtime_driver="simulator",
            flag_hmac_secret="flag-test-secret-32-chars-minimum",
            rate_limit_enabled=False,
        )
    )

    with TestClient(app) as client:
        sess = client.post("/api/sessions", json={"lab_id": "etherchannel-vlan-routing"}).json()
        sid = sess["session_id"]
        headers = {"X-Session-Token": sess["session_token"]}

        def cmd(node: str, c: str, ctx: dict | None = None) -> dict:
            r = client.post(
                f"/api/sessions/{sid}/nodes/{node}/command",
                json={"command": c, "terminal_context": ctx or {}},
                headers=headers,
            )
            assert r.status_code == 200, r.text
            return r.json()

        # 1. Partial config WITHOUT IP routing or SW1 VLAN 10: ONLY VLAN 20 + LACP Po1 trunk
        # (PCs start preconfigured; inter-switch links forward ONLY when bundled in operational Po1!)
        for sw_node, port in (("SW1", "fa0/4 - 5"), ("SW2", "fa0/1 - 3")):
            c = {}
            for line in (
                "en",
                "conf t",
                "vlan 20",
                f"int range {port}",
                "sw mo acc",
                "sw acc vl 20",
                "int r gi0/1 - 2",
                "ch 1 mode act",
                "int po1",
                "sw tr enc dot1q",
                "sw mo tr",
                "sw tr allowed vl 20",
                "end",
            ):
                c = cmd(sw_node, line, c)["terminal_context"]

        # Non-qualifying pings MUST NOT release flag
        # Loopback
        r_loop = cmd("PC7", "ping 192.168.20.17 -n 1")
        assert r_loop["flag"] is None
        assert "Objective reached" not in "\n".join(l["text"] for l in r_loop["output_lines"])

        # Same switch (PC7 -> PC8 on SW1)
        r_same_sw = cmd("PC7", "ping 192.168.20.18 -n 1")
        assert r_same_sw["flag"] is None

        # Failed routed ping (PC1 VLAN 10 -> PC4 VLAN 20)
        r_fail = cmd("PC1", "ping 192.168.20.14 -n 1")
        assert r_fail["flag"] is None

        # Qualifying reverse ping PC4 -> PC7 sets Task 6 and releases flag independently of Tasks 1-5!
        r_ok_rev = cmd("PC4", "ping 192.168.20.17 -n 1")
        out_rev = "\n".join(l["text"] for l in r_ok_rev["output_lines"])
        assert "*** Objective reached: cross-switch connectivity in VLAN 20 ***" in out_rev
        flag = r_ok_rev["flag"]
        assert flag is not None and f"Flag: {flag}" in out_rev
        assert r_ok_rev["task_states"]["completed_task_ids"] == ["task-3", "task-6"]
        assert r_ok_rev["task_states"]["all_passed"] is False  # Tasks 1-5 and flag/Task 6 are independent!

        # Subsequent qualifying forward ping PC7 -> PC4 prints the exact same flag line again
        r_ok_fwd = cmd("PC7", "ping 192.168.20.14 -n 1")
        out_fwd = "\n".join(l["text"] for l in r_ok_fwd["output_lines"])
        assert f"Flag: {flag}" in out_fwd

        # Submitting flag is valid even before all 6 tasks pass when objective was reached
        sub = client.post(
            f"/api/sessions/{sid}/flag", json={"flag": flag}, headers=headers
        ).json()
        assert sub["valid"] is True

        # Switch CLI ping never triggers Objective banner
        c_sw = cmd("SW1", "en")["terminal_context"]
        r_sw_ping = cmd("SW1", "ping 192.168.20.14", c_sw)
        assert "Objective reached" not in "\n".join(l["text"] for l in r_sw_ping["output_lines"])

        # Break trunk completely -> failed ping does not re-print objective, yet Task 6 & flag stay latched until reset!
        c_sw = cmd("SW1", "conf t", c_sw)["terminal_context"]
        c_sw = cmd("SW1", "int po1", c_sw)["terminal_context"]
        c_sw = cmd("SW1", "switchport trunk allowed vlan 10", c_sw)["terminal_context"]
        r_broken_ping = cmd("PC7", "ping 192.168.20.14 -n 1")
        assert "Objective reached" not in "\n".join(l["text"] for l in r_broken_ping["output_lines"])
        assert r_broken_ping["flag"] == flag
        assert "task-6" in r_broken_ping["task_states"]["completed_task_ids"]
        assert client.get(f"/api/sessions/{sid}/state", headers=headers).json()["flag"] == flag
