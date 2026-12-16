from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from app.config import Settings, settings
from app.db.database import create_db_engine, create_session_factory
from app.db.migrations import run_migrations
from app.db.repository import SessionRepository
from app.main import create_app
from app.runtime.base import (
    AdapterExecutionError,
    LabNotFoundError,
    MaxSessionsExceededError,
    NodeNotFoundError,
    ProvisionSessionSpec,
    SessionNotFoundError,
    UnresolvedPortMappingError,
)
from app.runtime.containerlab_adapter import ContainerlabAdapter
from app.runtime.dev_stub_adapter import DevStubRuntimeAdapter
from app.services.lab_loader import load_all_labs
from app.services.lab_runtime import LabRuntimeService


class FakeUtcClock:
    def __init__(self, initial: Optional[datetime] = None) -> None:
        self.now = initial or datetime(2026, 1, 1, 12, 0, 0)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now = self.now + timedelta(seconds=seconds)


from typing import Optional


def _make_service(
    tmp_path: Path,
    *,
    max_concurrent: int = 10,
    max_per_client: int = 6,
    active_duration: int = 3600,
    clock: Optional[FakeUtcClock] = None,
) -> LabRuntimeService:
    db_path = tmp_path / "test.db"
    engine = create_db_engine(f"sqlite:///{db_path}")
    run_migrations(engine)
    repo = SessionRepository(create_session_factory(engine))
    return LabRuntimeService(
        provider=DevStubRuntimeAdapter(),
        repository=repo,
        labs_dir=settings.labs_dir,
        max_concurrent_sessions=max_concurrent,
        max_sessions_per_client=max_per_client,
        active_duration_seconds=active_duration,
        utc_clock=clock or FakeUtcClock(),
    )


@pytest.mark.anyio
async def test_dev_stub_lifecycle_reset_and_expiry(tmp_path: Path) -> None:
    clock = FakeUtcClock()
    service = _make_service(tmp_path, clock=clock)

    session = await service.create_session("etherchannel-vlan-routing", owner_id="u1")
    assert session.status == "ready"
    assert session.driver == "dev_stub"
    assert session.is_real_emulation is False
    assert session.started_at == clock.now
    assert session.expires_at == clock.now + timedelta(seconds=3600)
    assert len(session.nodes) == 10

    endpoint = await service.open_device_console(
        session.session_id, "SW1", owner_id="u1"
    )
    assert endpoint.transport == "dev_stub"
    assert endpoint.is_real_emulation is False

    with pytest.raises(NodeNotFoundError):
        await service.open_device_console(
            session.session_id, "NONEXISTENT", owner_id="u1"
        )

    # Reset preserves exact expires_at
    clock.advance(600)
    reset_snap = await service.reset_session(session.session_id, owner_id="u1")
    assert reset_snap.expires_at == session.expires_at

    await service.stop_session(session.session_id, owner_id="u1")
    stopped = await service.get_session(session.session_id, owner_id="u1")
    assert stopped.status == "stopped"
    assert stopped.cleanup_status == "clean"


@pytest.mark.anyio
async def test_max_concurrent_sessions_and_expiry_reaper(tmp_path: Path) -> None:
    clock = FakeUtcClock()
    service = _make_service(
        tmp_path, max_concurrent=2, max_per_client=5, active_duration=120, clock=clock
    )

    s1 = await service.create_session("etherchannel-vlan-routing", owner_id="u1")
    clock.advance(30)
    s2 = await service.create_session("etherchannel-vlan-routing", owner_id="u2")

    with pytest.raises(MaxSessionsExceededError):
        await service.create_session("etherchannel-vlan-routing", owner_id="u3")

    # Advance past s1 expiry (3600s from lab.yaml), before s2 expiry
    clock.advance(3575)  # +3605s from s1 start, +3575s from s2 start
    expired = await service.cleanup_expired_sessions()
    assert expired == [s1.session_id]

    # Capacity freed for a new session
    s3 = await service.create_session("etherchannel-vlan-routing", owner_id="u3")
    assert s3.session_id != s1.session_id
    await service.shutdown()


@pytest.mark.anyio
async def test_unknown_lab_raises_not_found(tmp_path: Path) -> None:
    service = _make_service(tmp_path)
    with pytest.raises(LabNotFoundError):
        await service.create_session("no-such-lab")


@pytest.mark.anyio
async def test_containerlab_rejects_unresolved_ports(tmp_path: Path) -> None:
    lab = load_all_labs(settings.labs_dir)["etherchannel-vlan-routing"]
    adapter = ContainerlabAdapter(workdir=tmp_path)
    with pytest.raises(UnresolvedPortMappingError):
        await adapter.provision_session(
            ProvisionSessionSpec(session_id="s1", lab=lab)
        )


@pytest.mark.anyio
async def test_containerlab_generates_topology_when_ports_resolved(
    tmp_path: Path,
) -> None:
    commands_called: list[list[str]] = []

    async def fake_runner(args: list[str], cwd: Path) -> tuple[int, str, str]:
        commands_called.append(args)
        if "inspect" in args:
            payload = {
                "containers": [
                    {"name": "clab-netlab-sess1-SW1", "ipv4_address": "172.20.20.2/24"},
                ]
            }
            return 0, json.dumps(payload), ""
        return 0, "ok", ""

    lab = load_all_labs(settings.labs_dir)["etherchannel-vlan-routing"].model_copy(
        deep=True
    )
    lab.runtime_port_mappings = {
        "SW1": {p: f"eth{i+1}" for i, p in enumerate(lab.nodes[0].logical_ports)},
        "SW2": {p: f"eth{i+1}" for i, p in enumerate(lab.nodes[1].logical_ports)},
        **{f"PC{i}": {"nic0": "eth1"} for i in range(1, 9)},
    }

    adapter = ContainerlabAdapter(workdir=tmp_path, runner=fake_runner)
    info = await adapter.provision_session(
        ProvisionSessionSpec(session_id="sess1", lab=lab)
    )
    assert info.provider == "containerlab"
    assert info.nodes["SW1"].console.transport == "telnet"

    topo_file = tmp_path / "sess1" / "topology.clab.yml"
    parsed_topo = yaml.safe_load(topo_file.read_text(encoding="utf-8"))
    assert len(parsed_topo["topology"]["links"]) == 10

    await adapter.destroy_session("sess1", "netlab-sess1")
    assert not (tmp_path / "sess1").exists()


@pytest.mark.anyio
async def test_containerlab_raises_on_deploy_failure(tmp_path: Path) -> None:
    async def failing_runner(args: list[str], cwd: Path) -> tuple[int, str, str]:
        return 1, "", "docker daemon not running"

    lab = load_all_labs(settings.labs_dir)["etherchannel-vlan-routing"].model_copy(
        deep=True
    )
    lab.runtime_port_mappings = {
        "SW1": {p: f"eth{i+1}" for i, p in enumerate(lab.nodes[0].logical_ports)},
        "SW2": {p: f"eth{i+1}" for i, p in enumerate(lab.nodes[1].logical_ports)},
        **{f"PC{i}": {"nic0": "eth1"} for i in range(1, 9)},
    }
    adapter = ContainerlabAdapter(workdir=tmp_path, runner=failing_runner)

    with pytest.raises(AdapterExecutionError, match="docker daemon not running"):
        await adapter.provision_session(
            ProvisionSessionSpec(session_id="fail-sess", lab=lab)
        )


def test_sessions_api_endpoints(tmp_path: Path) -> None:
    test_settings = Settings(
        labs_dir=settings.labs_dir,
        database_url=f"sqlite:///{tmp_path / 'api.db'}",
        runtime_driver="dev_stub",
        max_concurrent_sessions=1,
        max_sessions_per_client=1,
    )
    test_app = create_app(test_settings)

    with TestClient(test_app) as client:
        not_found = client.post("/api/sessions", json={"lab_id": "unknown-lab"})
        assert not_found.status_code == 404

        created = client.post(
            "/api/sessions", json={"lab_id": "etherchannel-vlan-routing"}
        )
        assert created.status_code == 201
        payload = created.json()
        sid = payload["session_id"]
        assert payload["status"] == "ready"
        assert payload["active_duration_seconds"] == 3600
        assert len(payload["nodes"]) == 10

        limited = client.post(
            "/api/sessions", json={"lab_id": "etherchannel-vlan-routing"}
        )
        assert limited.status_code == 429

        state_res = client.get(f"/api/sessions/{sid}/state")
        assert state_res.status_code == 200
        assert state_res.json()["session_id"] == sid

        reset_res = client.post(f"/api/sessions/{sid}/reset")
        assert reset_res.status_code == 200
        assert reset_res.json()["expires_at"] == payload["expires_at"]

        del_res = client.delete(f"/api/sessions/{sid}")
        assert del_res.status_code == 204
