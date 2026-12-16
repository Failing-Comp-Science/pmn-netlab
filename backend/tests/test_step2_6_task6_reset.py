from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from typing import Sequence

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.db.database import create_db_engine, create_session_factory
from app.db.migrations import build_migrations, run_migrations
from app.db.repository import SessionRepository
from app.main import create_app
from app.runtime.simulator_adapter import SimulatorRuntimeAdapter
from app.services.lab_loader import load_all_labs
from app.simulation import initial_lab_state
from app.simulation.state import LabSimState
from app.simulation.state import LabSimState
from app.simulation.switch_cli import TerminalContext, execute_switch_command
from app.simulation.tasks import evaluate_tasks
from tests.test_simulation_step2 import SW1_SOLUTION, SW2_SOLUTION
from tests.test_step3_deployment import MutableUtcClock, _sqlite_settings


def _lab():
    return load_all_labs(settings.labs_dir)["etherchannel-vlan-routing"]


def _apply_switches(state: LabSimState) -> LabSimState:
    for node_id, cmds in (("SW1", SW1_SOLUTION), ("SW2", SW2_SOLUTION)):
        ctx = TerminalContext(mode="user")
        for cmd in cmds:
            res = execute_switch_command(state, node_id, ctx, cmd)
            state = res.updated_state
            ctx = res.updated_terminal_context
    return state


def test_task6_absent_initially_and_after_switch_solution_until_qualifying_ping(
    tmp_path: Path,
) -> None:
    clock = MutableUtcClock()
    app = create_app(_sqlite_settings(tmp_path, db_name="t6_init.db"))
    app.state.runtime_service._utc_clock = clock

    with TestClient(app) as client:
        sess = client.post("/api/sessions", json={"lab_id": "etherchannel-vlan-routing"}).json()
        sid = sess["session_id"]
        headers = {"X-Session-Token": sess["session_token"]}

        init_state = client.get(f"/api/sessions/{sid}/state", headers=headers).json()
        assert init_state["flag"] is None
        assert init_state["task_states"]["completed_task_ids"] == []
        assert init_state["task_states"]["all_passed"] is False

        for node_id, cmds in (("SW1", SW1_SOLUTION), ("SW2", SW2_SOLUTION)):
            ctx: dict = {}
            for cmd in cmds:
                r = client.post(
                    f"/api/sessions/{sid}/nodes/{node_id}/command",
                    json={"command": cmd, "terminal_context": ctx},
                    headers=headers,
                )
                assert r.status_code == 200
                ctx = r.json()["terminal_context"]

        after_sw = client.get(f"/api/sessions/{sid}/state", headers=headers).json()
        assert after_sw["task_states"]["completed_task_ids"] == [
            "task-1",
            "task-2",
            "task-3",
            "task-4",
            "task-5",
        ]
        assert after_sw["task_states"]["all_passed"] is False
        assert after_sw["flag"] is None


@pytest.mark.parametrize(
    ("src_pc", "dst_ip"),
    [
        ("PC7", "192.168.20.14"),  # SW1 VLAN 20 -> SW2 VLAN 20
        ("PC4", "192.168.20.17"),  # SW2 VLAN 20 -> SW1 VLAN 20
        ("PC8", "192.168.20.16"),  # SW1 PC8 -> SW2 PC6
    ],
)
def test_qualifying_cross_switch_ping_directions_complete_task6_and_release_flag(
    tmp_path: Path, src_pc: str, dst_ip: str
) -> None:
    clock = MutableUtcClock()
    app = create_app(_sqlite_settings(tmp_path, db_name=f"t6_{src_pc}.db"))
    app.state.runtime_service._utc_clock = clock

    with TestClient(app) as client:
        sess = client.post("/api/sessions", json={"lab_id": "etherchannel-vlan-routing"}).json()
        sid = sess["session_id"]
        headers = {"X-Session-Token": sess["session_token"]}

        for node_id, cmds in (("SW1", SW1_SOLUTION), ("SW2", SW2_SOLUTION)):
            ctx: dict = {}
            for cmd in cmds:
                ctx = client.post(
                    f"/api/sessions/{sid}/nodes/{node_id}/command",
                    json={"command": cmd, "terminal_context": ctx},
                    headers=headers,
                ).json()["terminal_context"]

        res = client.post(
            f"/api/sessions/{sid}/nodes/{src_pc}/command",
            json={"command": f"ping {dst_ip} -n 1", "terminal_context": {}},
            headers=headers,
        ).json()
        out = "\n".join(line["text"] for line in res["output_lines"])
        assert "*** Objective reached: cross-switch connectivity in VLAN 20 ***" in out
        flag = res["flag"]
        assert isinstance(flag, str) and flag.startswith("NETLAB{")
        assert f"Flag: {flag}" in out
        assert "task-6" in res["task_states"]["completed_task_ids"]
        assert res["task_states"]["all_passed"] is True

        # Repeat qualifying ping prints the identical flag again
        repeat = client.post(
            f"/api/sessions/{sid}/nodes/{src_pc}/command",
            json={"command": f"ping {dst_ip} -n 1", "terminal_context": {}},
            headers=headers,
        ).json()
        repeat_out = "\n".join(line["text"] for line in repeat["output_lines"])
        assert f"Flag: {flag}" in repeat_out


def test_non_qualifying_pings_and_checker_calls_never_set_objective(
    tmp_path: Path,
) -> None:
    lab = _lab()
    clock = MutableUtcClock()
    app = create_app(_sqlite_settings(tmp_path, db_name="t6_nonqual.db"))
    app.state.runtime_service._utc_clock = clock

    with TestClient(app) as client:
        sess = client.post("/api/sessions", json={"lab_id": "etherchannel-vlan-routing"}).json()
        sid = sess["session_id"]
        headers = {"X-Session-Token": sess["session_token"]}

        # Initial-state ping (before configuring switches) must NOT set Task 6 or flag
        r_pre = client.post(
            f"/api/sessions/{sid}/nodes/PC7/command",
            json={"command": "ping 192.168.20.14 -n 1", "terminal_context": {}},
            headers=headers,
        ).json()
        assert r_pre["flag"] is None
        assert "task-6" not in r_pre["task_states"]["completed_task_ids"]

        for node_id, cmds in (("SW1", SW1_SOLUTION), ("SW2", SW2_SOLUTION)):
            ctx: dict = {}
            for cmd in cmds:
                ctx = client.post(
                    f"/api/sessions/{sid}/nodes/{node_id}/command",
                    json={"command": cmd, "terminal_context": ctx},
                    headers=headers,
                ).json()["terminal_context"]

        non_qualifying = [
            ("PC7", "ping 192.168.20.17 -n 1"),  # loopback
            ("PC7", "ping 192.168.20.18 -n 1"),  # same switch SW1 (PC7 -> PC8)
            ("PC4", "ping 192.168.20.15 -n 1"),  # same switch SW2 (PC4 -> PC5)
            ("PC7", "ping 192.168.20.1 -n 1"),   # SVI gateway
            ("PC1", "ping 192.168.10.1 -n 1"),   # SVI gateway VLAN 10
            ("PC1", "ping 192.168.20.14 -n 1"),  # routed cross-VLAN ping
            ("PC4", "ping 192.168.10.11 -n 1"),  # routed cross-VLAN reverse
            ("PC7", "ping 192.168.20.99 -n 1"),  # unknown unreachable host
        ]
        for node_id, command in non_qualifying:
            resp = client.post(
                f"/api/sessions/{sid}/nodes/{node_id}/command",
                json={"command": command, "terminal_context": {}},
                headers=headers,
            ).json()
            out = "\n".join(line["text"] for line in resp["output_lines"])
            assert "Objective reached" not in out, (node_id, command)
            assert resp["flag"] is None, (node_id, command)
            assert "task-6" not in resp["task_states"]["completed_task_ids"], (node_id, command)

        # Switch CLI ping never triggers Task 6 or flag
        en_ctx = client.post(
            f"/api/sessions/{sid}/nodes/SW1/command",
            json={"command": "enable", "terminal_context": {}},
            headers=headers,
        ).json()["terminal_context"]
        sw_ping = client.post(
            f"/api/sessions/{sid}/nodes/SW1/command",
            json={"command": "ping 192.168.20.14", "terminal_context": en_ctx},
            headers=headers,
        ).json()
        assert sw_ping["flag"] is None
        assert "task-6" not in sw_ping["task_states"]["completed_task_ids"]

    # evaluate_tasks itself never mutates objectives.cross_switch_ping or calls can_reach
    pure_state = _apply_switches(initial_lab_state())
    with patch("app.simulation.reachability.can_reach") as spy_can_reach:
        ev = evaluate_tasks(pure_state, lab)
    spy_can_reach.assert_not_called()
    assert ev.by_id["task-6"].passed is False
    assert pure_state.objectives.cross_switch_ping is False


def test_breakage_latches_task6_and_flag_while_tasks_3_to_5_regress(
    tmp_path: Path,
) -> None:
    clock = MutableUtcClock()
    app = create_app(_sqlite_settings(tmp_path, db_name="t6_latch.db"))
    app.state.runtime_service._utc_clock = clock

    with TestClient(app) as client:
        sess = client.post("/api/sessions", json={"lab_id": "etherchannel-vlan-routing"}).json()
        sid = sess["session_id"]
        headers = {"X-Session-Token": sess["session_token"]}

        ctxs: dict[str, dict] = {"SW1": {}, "SW2": {}}
        for node_id, cmds in (("SW1", SW1_SOLUTION), ("SW2", SW2_SOLUTION)):
            for cmd in cmds:
                ctxs[node_id] = client.post(
                    f"/api/sessions/{sid}/nodes/{node_id}/command",
                    json={"command": cmd, "terminal_context": ctxs[node_id]},
                    headers=headers,
                ).json()["terminal_context"]

        ping_ok = client.post(
            f"/api/sessions/{sid}/nodes/PC7/command",
            json={"command": "ping 192.168.20.14 -n 1", "terminal_context": {}},
            headers=headers,
        ).json()
        flag = ping_ok["flag"]
        assert flag is not None
        assert ping_ok["task_states"]["all_passed"] is True

        # Break EtherChannel + trunk + routing on SW1
        for cmd in (
            "conf t",
            "no ip routing",
            "interface po1",
            "switchport trunk allowed vlan 10",
            "interface range gi0/1 - 2",
            "shutdown",
            "end",
        ):
            ctxs["SW1"] = client.post(
                f"/api/sessions/{sid}/nodes/SW1/command",
                json={"command": cmd, "terminal_context": ctxs["SW1"]},
                headers=headers,
            ).json()["terminal_context"]

        st = client.get(f"/api/sessions/{sid}/state", headers=headers).json()
        completed = st["task_states"]["completed_task_ids"]
        assert "task-3" not in completed
        assert "task-4" not in completed
        assert "task-5" not in completed
        assert "task-6" in completed
        assert st["task_states"]["all_passed"] is False
        assert st["flag"] == flag


def test_reset_clears_objective_flag_arp_configs_invalidates_old_flag_and_keeps_expiry(
    tmp_path: Path,
) -> None:
    clock = MutableUtcClock()
    app = create_app(_sqlite_settings(tmp_path, db_name="t6_reset.db"))
    app.state.runtime_service._utc_clock = clock

    with TestClient(app) as client:
        sess = client.post("/api/sessions", json={"lab_id": "etherchannel-vlan-routing"}).json()
        sid = sess["session_id"]
        orig_expires = sess["expires_at"]
        headers = {"X-Session-Token": sess["session_token"]}

        def run_script(node_id: str, cmds: Sequence[str]) -> None:
            ctx: dict = {}
            for cmd in cmds:
                ctx = client.post(
                    f"/api/sessions/{sid}/nodes/{node_id}/command",
                    json={"command": cmd, "terminal_context": ctx},
                    headers=headers,
                ).json()["terminal_context"]

        run_script("SW1", SW1_SOLUTION)
        run_script("SW2", SW2_SOLUTION)
        first_ping = client.post(
            f"/api/sessions/{sid}/nodes/PC7/command",
            json={"command": "ping 192.168.20.14 -n 1", "terminal_context": {}},
            headers=headers,
        ).json()
        first_flag = first_ping["flag"]
        assert first_flag is not None

        # ARP cache populated on PC7 before reset
        arp_before = client.post(
            f"/api/sessions/{sid}/nodes/PC7/command",
            json={"command": "arp -a", "terminal_context": {}},
            headers=headers,
        ).json()
        assert "192.168.20.14" in "\n".join(l["text"] for l in arp_before["output_lines"])

        def _iso_utc(value: str) -> datetime:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)

        # Advance 5 minutes and reset
        clock.advance(300)
        reset_res = client.post(f"/api/sessions/{sid}/reset", headers=headers)
        assert reset_res.status_code == 200
        assert _iso_utc(reset_res.json()["expires_at"]) == _iso_utc(orig_expires)

        # Objective, flag, ARP table, switch configs cleared
        after_state = client.get(f"/api/sessions/{sid}/state", headers=headers).json()
        assert after_state["flag"] is None
        assert after_state["task_states"]["completed_task_ids"] == []
        assert _iso_utc(after_state["expires_at"]) == _iso_utc(orig_expires)

        arp_after = client.post(
            f"/api/sessions/{sid}/nodes/PC7/command",
            json={"command": "arp -a", "terminal_context": {}},
            headers=headers,
        ).json()
        assert "No ARP Entries Found" in "\n".join(l["text"] for l in arp_after["output_lines"])

        sw_run = client.post(
            f"/api/sessions/{sid}/nodes/SW1/command",
            json={"command": "do show vlan brief", "terminal_context": {}},
            headers=headers,
        ).json()
        assert "VLAN 10" not in "\n".join(l["text"] for l in sw_run["output_lines"])

        # Old flag rejected after reset
        old_submit = client.post(
            f"/api/sessions/{sid}/flag", json={"flag": first_flag}, headers=headers
        ).json()
        assert old_submit["valid"] is False

        # Reconfigure and complete qualifying ping again -> new DIFFERENT valid flag
        run_script("SW1", SW1_SOLUTION)
        run_script("SW2", SW2_SOLUTION)
        second_ping = client.post(
            f"/api/sessions/{sid}/nodes/PC7/command",
            json={"command": "ping 192.168.20.14 -n 1", "terminal_context": {}},
            headers=headers,
        ).json()
        second_flag = second_ping["flag"]
        assert second_flag is not None
        assert second_flag != first_flag
        assert client.post(
            f"/api/sessions/{sid}/flag", json={"flag": second_flag}, headers=headers
        ).json()["valid"] is True


def test_migration_006_add_reset_count_idempotent(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'mig006.db'}"
    engine = create_db_engine(db_url)
    applied_first = run_migrations(engine)
    assert "006_add_reset_count" in applied_first
    assert run_migrations(engine) == []

    # Verify upgrade path from a DB already at 005
    engine2 = create_db_engine(f"sqlite:///{tmp_path / 'mig_from_005.db'}")
    migrations_all = build_migrations("sqlite")
    with engine2.begin() as conn:
        from sqlalchemy import text

        conn.execute(
            text(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "id VARCHAR(128) PRIMARY KEY, applied_at DATETIME DEFAULT CURRENT_TIMESTAMP)"
            )
        )
        for ver, stmts in migrations_all[:5]:
            for stmt in stmts:
                conn.execute(text(stmt))
            conn.execute(
                text("INSERT INTO schema_migrations (id) VALUES (:id)"),
                {"id": ver},
            )
    applied_upgrade = run_migrations(engine2)
    assert "006_add_reset_count" in applied_upgrade
    assert applied_upgrade[0] == "006_add_reset_count"
    assert run_migrations(engine2) == []


@pytest.mark.anyio
async def test_cas_saves_arp_and_objective_together_and_retries_on_conflict(
    tmp_path: Path,
) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'cas_pc.db'}")
    run_migrations(engine)
    repo = SessionRepository(create_session_factory(engine))
    lab = _lab()
    now = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)
    solved_sw = _apply_switches(initial_lab_state())
    from app.simulation import dump_state

    rec = repo.create(
        session_id="cas-pc-1",
        lab_id="etherchannel-vlan-routing",
        owner_reference="cas-tester",
        runtime_provider="simulator",
        owner_token_hash="hash-cas",
        created_at=now,
        provisioning_deadline_at=now + timedelta(seconds=300),
        initial_status="ready",
        started_at=now,
        expires_at=now + timedelta(seconds=3600),
        sim_state_json=dump_state(solved_sw),
    )
    adapter = SimulatorRuntimeAdapter(repository=repo)

    orig_save = repo.save_state_if_revision
    conflict_injected = False

    def racing_save(session_id: str, new_state: LabSimState, expected_revision: int) -> bool:
        nonlocal conflict_injected
        if not conflict_injected:
            conflict_injected = True
            # Competing terminal updates SW1 hostname at expected_revision first!
            competing = repo.get_state(session_id)
            assert competing is not None
            competing_next = competing.model_copy(
                update={
                    "switches": {
                        **competing.switches,
                        "SW1": competing.switches["SW1"].model_copy(
                            update={"hostname": "SW1-CONCURRENT"}
                        ),
                    }
                }
            )
            assert orig_save(session_id, competing_next, expected_revision) is True
        return orig_save(session_id, new_state, expected_revision)

    repo.save_state_if_revision = racing_save  # type: ignore[method-assign]
    pc_res = await adapter.execute_pc_cli(rec.id, "PC7", "ping 192.168.20.14 -n 1")
    assert conflict_injected is True
    assert pc_res.qualifying_cross_switch_ping is True

    final_state = repo.get_state(rec.id)
    assert final_state is not None
    assert final_state.switches["SW1"].hostname == "SW1-CONCURRENT"
    assert final_state.objectives.cross_switch_ping is True
    assert final_state.objectives.cross_switch_ping_revision == final_state.revision
    assert "192.168.20.14" in final_state.pcs["PC7"].arp_table
