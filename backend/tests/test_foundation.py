from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, settings
from app.db.database import create_db_engine, create_session_factory
from app.db.migrations import run_migrations
from app.db.repository import InvalidStateTransitionError, SessionRepository
from app.main import create_app
from app.runtime.base import (
    CleanupInspectionResult,
    CleanupResult,
    ProvisionSessionSpec,
    RuntimeConfigurationError,
    SessionExpiredError,
    UnresolvedPortMappingError,
)
from app.runtime.dev_stub_adapter import DevStubRuntimeAdapter
from app.runtime.provider_stubs import CmlRuntimeAdapter, Gns3RuntimeAdapter
from app.schemas.lab import LabDefinition
from app.services.lab_loader import load_all_labs
from app.services.lab_runtime import LabRuntimeService
from app.services.pc_commands import format_pc_output, parse_pc_command


class FakeUtcClock:
    def __init__(self, initial: Optional[datetime] = None) -> None:
        self.now = initial or datetime(2026, 3, 1, 10, 0, 0)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now = self.now + timedelta(seconds=seconds)


def _load_first_lab_dict() -> dict:
    lab = load_all_labs(settings.labs_dir)["etherchannel-vlan-routing"]
    return lab.model_dump()


def test_lab_definition_counts_and_static_addressing() -> None:
    lab = load_all_labs(settings.labs_dir)["etherchannel-vlan-routing"]
    assert len(lab.nodes) == 10
    assert len(lab.links) == 10

    expected_pcs = {
        "PC1": ("192.168.10.11", 24, "192.168.10.1", 10),
        "PC2": ("192.168.10.12", 24, "192.168.10.1", 10),
        "PC3": ("192.168.10.13", 24, "192.168.10.1", 10),
        "PC4": ("192.168.20.14", 24, "192.168.20.1", 20),
        "PC5": ("192.168.20.15", 24, "192.168.20.1", 20),
        "PC6": ("192.168.20.16", 24, "192.168.20.1", 20),
        "PC7": ("192.168.20.17", 24, "192.168.20.1", 20),
        "PC8": ("192.168.20.18", 24, "192.168.20.1", 20),
    }
    by_name = {n.name: n for n in lab.nodes}
    for name, (ip, prefix, gw, vlan) in expected_pcs.items():
        addr = by_name[name].addressing
        assert addr is not None
        assert addr.ip == ip
        assert addr.prefix_len == prefix
        assert addr.gateway == gw
        assert addr.target_vlan == vlan


def test_invalid_links_reused_ports_and_bad_subnets_rejected() -> None:
    # 1. Reused logical port rejected
    reused = _load_first_lab_dict()
    reused["links"][0]["endpoints"][0]["port"] = "FastEthernet0/1"
    with pytest.raises(Exception, match="reused"):
        LabDefinition.model_validate(reused)

    # 2. Undeclared port rejected
    undeclared = _load_first_lab_dict()
    undeclared["links"][0]["endpoints"][0]["port"] = "nonexistent_port"
    with pytest.raises(Exception, match="undeclared port"):
        LabDefinition.model_validate(undeclared)

    # 3. Self-link rejected
    self_link = _load_first_lab_dict()
    self_link["links"][0]["endpoints"] = [
        {"node": "SW1", "port": "GigabitEthernet0/1"},
        {"node": "SW1", "port": "GigabitEthernet0/2"},
    ]
    with pytest.raises(Exception, match="Self-link"):
        LabDefinition.model_validate(self_link)

    # 4. Duplicate PC IP rejected
    dup_ip = _load_first_lab_dict()
    for n in dup_ip["nodes"]:
        if n["name"] == "PC2":
            n["addressing"]["ip"] = "192.168.10.11"
    with pytest.raises(Exception, match="Duplicate PC IP"):
        LabDefinition.model_validate(dup_ip)

    # 5. Gateway outside PC subnet rejected
    bad_gw = _load_first_lab_dict()
    for n in bad_gw["nodes"]:
        if n["name"] == "PC1":
            n["addressing"]["gateway"] = "192.168.20.1"
    with pytest.raises(Exception, match="not in subnet"):
        LabDefinition.model_validate(bad_gw)

    # 6. Inter-switch link count mismatch rejected
    wrong_isl = _load_first_lab_dict()
    wrong_isl["links"] = [
        l for l in wrong_isl["links"] if l["id"] != "link-uplink-b"
    ]
    with pytest.raises(Exception, match="Expected 2 inter-switch links"):
        LabDefinition.model_validate(wrong_isl)


@pytest.mark.anyio
async def test_unresolved_ports_prevent_real_provisioning() -> None:
    lab = load_all_labs(settings.labs_dir)["etherchannel-vlan-routing"]
    spec = ProvisionSessionSpec(session_id="sess-real-1", lab=lab)

    for provider in (CmlRuntimeAdapter(), Gns3RuntimeAdapter()):
        readiness = await provider.check_host_readiness()
        assert readiness.ready is False
        assert readiness.is_real_emulation is True
        with pytest.raises(UnresolvedPortMappingError):
            await provider.provision_session(spec)


def test_production_rejects_dev_stub_runtime(tmp_path: Path) -> None:
    prod_settings = Settings(
        labs_dir=settings.labs_dir,
        database_url=f"sqlite:///{tmp_path / 'prod.db'}",
        environment="production",
        runtime_driver="dev_stub",
    )
    with pytest.raises(RuntimeConfigurationError, match="dev_stub"):
        create_app(prod_settings)


@pytest.mark.anyio
async def test_session_3600s_expiry_reset_reconnect_and_restart_invariants(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "persistent.db"
    db_url = f"sqlite:///{db_file}"
    clock = FakeUtcClock()

    engine1 = create_db_engine(db_url)
    applied = run_migrations(engine1)
    assert applied == [
        "001_create_sessions_table",
        "002_add_owner_token_hash",
        "003_add_sim_state_json",
        "004_add_flag_released_at",
        "005_create_rate_limits_table",
        "006_add_reset_count",
        "007_add_sessions_expires_at_index",
    ]
    # Migrations are idempotent
    assert run_migrations(engine1) == []

    repo1 = SessionRepository(create_session_factory(engine1))
    svc1 = LabRuntimeService(
        provider=DevStubRuntimeAdapter(),
        repository=repo1,
        labs_dir=settings.labs_dir,
        active_duration_seconds=3600,
        utc_clock=clock,
    )

    snap = await svc1.create_session("etherchannel-vlan-routing", owner_id="alice")
    assert snap.status == "ready"
    assert snap.started_at == clock.now
    assert snap.expires_at == clock.now + timedelta(seconds=3600)
    original_expiry = snap.expires_at

    # Advance 1000s, reset session -> expires_at MUST stay unchanged
    clock.advance(1000)
    after_reset = await svc1.reset_session(snap.session_id, owner_id="alice")
    assert after_reset.expires_at == original_expiry

    # PC refresh command must NOT extend expires_at
    clock.advance(500)
    res, out = await svc1.execute_pc_command(
        snap.session_id, "PC1", "refresh", owner_id="alice"
    )
    assert res.success is True
    assert "192.168.10.11" in out
    after_refresh = await svc1.get_session(snap.session_id, owner_id="alice")
    assert after_refresh.expires_at == original_expiry

    # Simulate backend restart: fresh engine, repository, and service against same SQLite DB
    engine1.dispose()
    engine2 = create_db_engine(db_url)
    run_migrations(engine2)
    repo2 = SessionRepository(create_session_factory(engine2))
    svc2 = LabRuntimeService(
        provider=DevStubRuntimeAdapter(),
        repository=repo2,
        labs_dir=settings.labs_dir,
        active_duration_seconds=3600,
        utc_clock=clock,
    )
    # Reconnect/read after restart sees exact same expires_at (still 2100s remaining)
    reloaded = await svc2.get_session(snap.session_id, owner_id="alice")
    assert reloaded.expires_at == original_expiry

    # Advance past 3600s -> expired sessions cannot accept device operations
    clock.advance(2105)
    with pytest.raises(SessionExpiredError):
        await svc2.open_device_console(snap.session_id, "SW1", owner_id="alice")
    with pytest.raises(SessionExpiredError):
        await svc2.execute_pc_command(
            snap.session_id, "PC1", "ipconfig", owner_id="alice"
        )
    with pytest.raises(SessionExpiredError):
        await svc2.reset_session(snap.session_id, owner_id="alice")

    expired_snap = await svc2.get_session(snap.session_id, owner_id="alice")
    assert expired_snap.status == "stopped"
    assert expired_snap.cleanup_status == "clean"
    engine2.dispose()


@pytest.mark.anyio
async def test_incomplete_cleanup_does_not_mark_clean_until_verified(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "cleanup.db"
    engine = create_db_engine(f"sqlite:///{db_file}")
    run_migrations(engine)
    repo = SessionRepository(create_session_factory(engine))
    clock = FakeUtcClock()

    class FlakyCleanupStub(DevStubRuntimeAdapter):
        clean_flag = False

        async def destroy_session(
            self, session_id: str, runtime_reference: Optional[str]
        ) -> CleanupResult:
            return CleanupResult(
                runtime_reference=runtime_reference,
                provider=self.provider_name,
                destroyed=True,
            )

        async def inspect_cleanup(
            self, runtime_reference: str
        ) -> CleanupInspectionResult:
            if not self.clean_flag:
                return CleanupInspectionResult(
                    runtime_reference=runtime_reference,
                    provider=self.provider_name,
                    clean=False,
                    remaining_resources=["leftover-bridge"],
                )
            return CleanupInspectionResult(
                runtime_reference=runtime_reference,
                provider=self.provider_name,
                clean=True,
            )

    stub = FlakyCleanupStub()
    service = LabRuntimeService(
        provider=stub,
        repository=repo,
        labs_dir=settings.labs_dir,
        utc_clock=clock,
    )
    snap = await service.create_session("etherchannel-vlan-routing", owner_id="bob")
    clock.advance(3605)

    # First expiry pass leaves cleanup_status == 'incomplete' because resources remain
    await service.cleanup_expired_sessions()
    rec = repo.get(snap.session_id)
    assert rec is not None
    assert rec.status == "stopping"
    assert rec.cleanup_status == "incomplete"

    # Once remaining resources are gone, retry marks stopped + clean
    stub.clean_flag = True
    await service.cleanup_expired_sessions()
    rec2 = repo.get(snap.session_id)
    assert rec2 is not None
    assert rec2.status == "stopped"
    assert rec2.cleanup_status == "clean"
    engine.dispose()


def test_repository_rejects_illegal_state_transitions(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'states.db'}")
    run_migrations(engine)
    repo = SessionRepository(create_session_factory(engine))
    now = datetime(2026, 3, 1, 10, 0, 0)

    repo.create(
        session_id="s-state",
        owner_reference="u1",
        lab_id="etherchannel-vlan-routing",
        runtime_provider="dev_stub",
        created_at=now,
        provisioning_deadline_at=now + timedelta(seconds=300),
    )
    repo.transition("s-state", "ready", now=now, active_duration_seconds=3600)
    with pytest.raises(InvalidStateTransitionError):
        repo.transition("s-state", "stopped", now=now + timedelta(seconds=10))
    repo.transition("s-state", "stopping", now=now + timedelta(seconds=10))
    repo.transition("s-state", "stopped", now=now + timedelta(seconds=12))

    with pytest.raises(InvalidStateTransitionError):
        repo.transition("s-state", "ready", now=now + timedelta(seconds=20))
    engine.dispose()


def test_pc_command_contract_parsing_and_execution(tmp_path: Path) -> None:
    # Parser rejects shell injection and unknown commands
    bad = parse_pc_command("ping 192.168.10.1; rm -rf /")
    assert bad.kind == "unsupported"
    assert bad.parse_error is not None

    test_settings = Settings(
        labs_dir=settings.labs_dir,
        database_url=f"sqlite:///{tmp_path / 'pc.db'}",
        runtime_driver="dev_stub",
    )
    app = create_app(test_settings)
    with TestClient(app) as client:
        sid = client.post(
            "/api/sessions", json={"lab_id": "etherchannel-vlan-routing"}
        ).json()["session_id"]

        for cmd, expected_substr in [
            ("help", "NetLab Networking Console"),
            ("ipconfig", "192.168.10.11"),
            ("ipconfig /all", "Addressing Mode"),
            ("ifconfig", "inet 192.168.10.11"),
            ("arp -a", "No ARP entries"),
            ("route print", "192.168.10.1"),
            ("ipconfig /renew", "no DHCP lease is available to renew"),
            ("refresh", "static configuration reapplied"),
        ]:
            res = client.post(
                f"/api/sessions/{sid}/nodes/PC1/pc-command",
                json={"command": cmd},
            )
            assert res.status_code == 200
            assert expected_substr in res.json()["output"]

        # ping in dev_stub must NOT fabricate ICMP success
        ping_res = client.post(
            f"/api/sessions/{sid}/nodes/PC1/pc-command",
            json={"command": "ping 192.168.20.14"},
        ).json()
        assert ping_res["success"] is False
        assert "never fabricates ICMP" in ping_res["output"]
