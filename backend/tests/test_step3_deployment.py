from __future__ import annotations

import os
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

import pytest
from fastapi.testclient import TestClient

from app.config import DEFAULT_DEV_HMAC_SECRET, Settings, settings
from app.db.database import create_db_engine, create_session_factory
from app.db.migrations import run_migrations
from app.db.repository import SessionRepository
from app.main import create_app
from app.runtime.base import RuntimeConfigurationError
from app.simulation.state import dump_state, initial_lab_state
from tests.test_simulation_step2 import SW1_SOLUTION, SW2_SOLUTION


class MutableUtcClock:
    def __init__(self, initial: datetime | None = None) -> None:
        self.now = initial or datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now = self.now + timedelta(seconds=seconds)


def _sqlite_settings(tmp_path: Path, db_name: str = "step3.db", **overrides) -> Settings:
    kwargs = dict(
        labs_dir=settings.labs_dir,
        database_url=f"sqlite:///{tmp_path / db_name}",
        environment="development",
        runtime_driver="simulator",
        flag_hmac_secret="x" * 32,
        rate_limit_enabled=False,
    )
    kwargs.update(overrides)
    return Settings(**kwargs)


# ---------------------------------------------------------------------------
# 1. Repository contract tests (SQLite always; Postgres opt-in via env var)
# ---------------------------------------------------------------------------


def _run_repository_contract(db_url: str, cleanup_fn: Callable[[SessionRepository, str], None] | None = None) -> None:
    engine = create_db_engine(db_url)
    applied = run_migrations(engine)
    assert "005_create_rate_limits_table" in applied or applied == []
    assert run_migrations(engine) == []

    repo = SessionRepository(create_session_factory(engine))
    sid = f"contract-{secrets.token_hex(6)}"
    now = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)
    expires = now + timedelta(seconds=2700)
    initial_state = initial_lab_state()

    try:
        repo.create(
            session_id=sid,
            lab_id="etherchannel-vlan-routing",
            owner_reference="alice",
            runtime_provider="simulator",
            owner_token_hash="hash-" + secrets.token_hex(8),
            created_at=now,
            provisioning_deadline_at=now + timedelta(seconds=300),
            initial_status="ready",
            started_at=now,
            expires_at=expires,
            sim_state_json=dump_state(initial_state),
        )

        loaded = repo.get_state(sid)
        assert loaded is not None
        assert loaded.revision == 1

        # CAS write succeeds on expected revision 1 -> becomes revision 2
        updated_state = loaded.model_copy(
            update={
                "switches": {
                    **loaded.switches,
                    "SW1": loaded.switches["SW1"].model_copy(update={"hostname": "SW1-R2"}),
                }
            }
        )
        assert repo.save_state_if_revision(sid, updated_state, expected_revision=1) is True
        after = repo.get_state(sid)
        assert after is not None
        assert after.revision == 2
        assert after.switches["SW1"].hostname == "SW1-R2"

        # Stale CAS write at revision 1 is atomically rejected
        assert repo.save_state_if_revision(sid, updated_state, expected_revision=1) is False
        assert repo.get_state(sid).revision == 2  # type: ignore[union-attr]

        # mark_flag_released is idempotent (WHERE flag_released_at IS NULL)
        t1 = now + timedelta(minutes=5)
        t2 = now + timedelta(minutes=10)
        rec1 = repo.mark_flag_released(sid, t1)
        rec2 = repo.mark_flag_released(sid, t2)
        assert rec1.flag_released_at is not None
        assert rec2.flag_released_at == rec1.flag_released_at

        # reset_sim_state preserves started_at & expires_at, clears flag_released_at, increments reset_count, bumps revision
        assert rec1.reset_count == 0
        reset_rec = repo.reset_sim_state(
            sid, initial_lab_state(), now=now + timedelta(minutes=15)
        )
        assert reset_rec.flag_released_at is None
        assert reset_rec.reset_count == 1
        assert reset_rec.expires_at == rec1.expires_at
        assert repo.get_state(sid).revision == 3  # type: ignore[union-attr]

        # Re-release flag so we also confirm audit timestamp survives retention cleanup
        re_released = repo.mark_flag_released(sid, now + timedelta(minutes=20))
        assert re_released.flag_released_at is not None

        # cleanup_expired_retention only wipes sessions expired beyond cutoff
        not_due = repo.cleanup_expired_retention(expires - timedelta(seconds=1), now=now)
        assert not_due == 0
        assert repo.get(sid).sim_state_json is not None  # type: ignore[union-attr]

        cleaned = repo.cleanup_expired_retention(expires + timedelta(seconds=1), now=expires + timedelta(seconds=10))
        assert cleaned >= 1
        after_clean = repo.get(sid)
        assert after_clean is not None
        assert after_clean.sim_state_json is None
        assert after_clean.owner_token_hash is None
        assert after_clean.status == "stopped"
        assert after_clean.cleanup_status == "clean"
        assert after_clean.flag_released_at is not None
    finally:
        if cleanup_fn is not None:
            cleanup_fn(repo, sid)
        engine.dispose()


def test_repository_contract_sqlite(tmp_path: Path) -> None:
    _run_repository_contract(f"sqlite:///{tmp_path / 'repo_contract.db'}")


def test_repository_contract_postgres() -> None:
    pg_url = os.environ.get("NETLAB_TEST_POSTGRES_URL")
    if not pg_url:
        pytest.skip("NETLAB_TEST_POSTGRES_URL is not set; skipping live Postgres contract test.")
    _run_repository_contract(pg_url)


# ---------------------------------------------------------------------------
# 2. Stateless continuity across two fresh app instances (no shared memory)
# ---------------------------------------------------------------------------


def test_stateless_continuity_across_two_fresh_app_instances(tmp_path: Path) -> None:
    db_path = tmp_path / "stateless.db"
    cfg = _sqlite_settings(tmp_path, db_name=db_path.name)

    app1 = create_app(cfg)
    with TestClient(app1) as c1:
        create_res = c1.post("/api/sessions", json={"lab_id": "etherchannel-vlan-routing"})
        assert create_res.status_code == 201
        sid = create_res.json()["session_id"]
        token = create_res.json()["session_token"]
        headers = {"X-Session-Token": token}

        # Run configuration commands via instance 1
        ctx: dict = {}
        for cmd in ("enable", "conf t", "vlan 10", "name CORP_DATA", "end"):
            r = c1.post(
                f"/api/sessions/{sid}/nodes/SW1/command",
                json={"command": cmd, "terminal_context": ctx},
                headers=headers,
            )
            assert r.status_code == 200
            ctx = r.json()["terminal_context"]
        rev_after_app1 = r.json()["revision"]

    # Completely fresh app instance pointing at the same DB (zero shared memory)
    app2 = create_app(cfg)
    with TestClient(app2) as c2:
        state_res = c2.get(f"/api/sessions/{sid}/state", headers=headers)
        assert state_res.status_code == 200
        assert state_res.json()["revision"] == rev_after_app1

        show_res = c2.post(
            f"/api/sessions/{sid}/nodes/SW1/command",
            json={"command": "show vlan brief", "terminal_context": {"mode": "priv"}},
            headers=headers,
        )
        assert show_res.status_code == 200
        out = "\n".join(line["text"] for line in show_res.json()["output_lines"])
        assert "CORP_DATA" in out


# ---------------------------------------------------------------------------
# 3. CAS retry and 409 conflict behavior on command endpoint
# ---------------------------------------------------------------------------


def test_concurrent_cas_retry_and_409_on_persistent_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(_sqlite_settings(tmp_path, db_name="cas.db"))
    with TestClient(app) as client:
        create_res = client.post("/api/sessions", json={"lab_id": "etherchannel-vlan-routing"})
        sid = create_res.json()["session_id"]
        token = create_res.json()["session_token"]
        headers = {"X-Session-Token": token}

        repo = app.state.runtime_service.repository
        orig_save = repo.save_state_if_revision
        attempts = {"count": 0}

        def fail_once_then_succeed(session_id: str, new_state, expected_revision: int) -> bool:
            attempts["count"] += 1
            if attempts["count"] == 1:
                return False
            return orig_save(session_id, new_state, expected_revision)

        monkeypatch.setattr(repo, "save_state_if_revision", fail_once_then_succeed)
        ok_res = client.post(
            f"/api/sessions/{sid}/nodes/SW1/command",
            json={"command": "enable", "terminal_context": {}},
            headers=headers,
        )
        # "enable" alone isn't config_changed, so run a config-changing command
        monkeypatch.setattr(repo, "save_state_if_revision", fail_once_then_succeed)
        attempts["count"] = 0
        retry_res = client.post(
            f"/api/sessions/{sid}/nodes/SW1/command",
            json={"command": "vlan 10", "terminal_context": {"mode": "config"}},
            headers=headers,
        )
        assert retry_res.status_code == 200
        assert attempts["count"] == 2

        # Persistent conflict across retries yields HTTP 409
        monkeypatch.setattr(repo, "save_state_if_revision", lambda *_args, **_kw: False)
        conflict_res = client.post(
            f"/api/sessions/{sid}/nodes/SW1/command",
            json={"command": "vlan 20", "terminal_context": {"mode": "config"}},
            headers=headers,
        )
        assert conflict_res.status_code == 409


# ---------------------------------------------------------------------------
# 4. Full HTTP solution + reset preserves expires_at & flag + expiry returns 410
# ---------------------------------------------------------------------------


def test_http_solution_reset_clears_flag_preserves_expiry_and_returns_410(tmp_path: Path) -> None:
    clock = MutableUtcClock()
    app = create_app(_sqlite_settings(tmp_path, db_name="full_flow.db"))
    app.state.runtime_service._utc_clock = clock

    with TestClient(app) as client:
        res = client.post("/api/sessions", json={"lab_id": "etherchannel-vlan-routing"})
        assert res.status_code == 201
        data = res.json()
        sid = data["session_id"]
        orig_expires = data["expires_at"]
        headers = {"X-Session-Token": data["session_token"]}

        def run_script(node: str, cmds: tuple[str, ...]) -> dict:
            ctx: dict = {}
            last: dict = {}
            for cmd in cmds:
                r = client.post(
                    f"/api/sessions/{sid}/nodes/{node}/command",
                    json={"command": cmd, "terminal_context": ctx},
                    headers=headers,
                )
                assert r.status_code == 200, r.text
                last = r.json()
                ctx = last["terminal_context"]
            return last

        run_script("SW1", SW1_SOLUTION)
        last_sw2 = run_script("SW2", SW2_SOLUTION)
        assert last_sw2["task_states"]["all_passed"] is False
        assert len(last_sw2["task_states"]["completed_task_ids"]) == 5
        assert last_sw2["flag"] is None

        # Cross-switch VLAN 20 ping completes Task 6 and releases the flag
        ping_res = client.post(
            f"/api/sessions/{sid}/nodes/PC7/command",
            json={"command": "ping 192.168.20.14 -n 1", "terminal_context": {}},
            headers=headers,
        ).json()
        assert ping_res["task_states"]["all_passed"] is True
        assert len(ping_res["task_states"]["completed_task_ids"]) == 6
        released_flag = ping_res["flag"]
        assert released_flag is not None and released_flag.startswith("NETLAB{")
        assert (
            client.post(
                f"/api/sessions/{sid}/flag",
                json={"flag": released_flag},
                headers=headers,
            ).json()["valid"]
            is True
        )

        def _iso_utc(value: str) -> datetime:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)

        # Reset restores initial lab state (PCs preconfigured, switches unconfigured), clears flag, keeps expires_at
        clock.advance(120)
        reset_res = client.post(f"/api/sessions/{sid}/reset", headers=headers)
        assert reset_res.status_code == 200
        assert _iso_utc(reset_res.json()["expires_at"]) == _iso_utc(orig_expires)

        after_reset = client.get(f"/api/sessions/{sid}/state", headers=headers).json()
        assert _iso_utc(after_reset["expires_at"]) == _iso_utc(orig_expires)
        assert after_reset["flag"] is None
        assert after_reset["revision"] > ping_res["revision"]
        assert after_reset["task_states"]["all_passed"] is False
        assert after_reset["task_states"]["completed_task_ids"] == []
        # Old flag from before reset must be rejected by Submit
        assert (
            client.post(
                f"/api/sessions/{sid}/flag",
                json={"flag": released_flag},
                headers=headers,
            ).json()["valid"]
            is False
        )

        # Advance past 3600s -> 410 Gone and no mutation
        clock.advance(3600)
        rev_before_exp = after_reset["revision"]
        assert client.get(f"/api/sessions/{sid}/state", headers=headers).status_code == 410
        assert (
            client.post(
                f"/api/sessions/{sid}/nodes/SW1/command",
                json={"command": "enable", "terminal_context": {}},
                headers=headers,
            ).status_code
            == 410
        )
        assert app.state.runtime_service.repository.get_state(sid).revision == rev_before_exp  # type: ignore[union-attr]


# ---------------------------------------------------------------------------
# 5. Internal cron cleanup auth & retention window
# ---------------------------------------------------------------------------


def test_internal_cleanup_auth_and_retention(tmp_path: Path) -> None:
    clock = MutableUtcClock()
    app = create_app(
        _sqlite_settings(
            tmp_path,
            db_name="cron.db",
            cron_secret="super-secret-cron-token-1234",
            cleanup_retention_seconds=3600,
        )
    )
    app.state.runtime_service._utc_clock = clock

    with TestClient(app) as client:
        s1 = client.post("/api/sessions", json={"lab_id": "etherchannel-vlan-routing"}).json()["session_id"]
        clock.advance(1800)
        s2 = client.post("/api/sessions", json={"lab_id": "etherchannel-vlan-routing"}).json()["session_id"]

        # Reject missing or invalid cron secrets
        assert client.get("/internal/cleanup").status_code == 401
        assert client.post("/internal/cleanup").status_code == 401
        assert (
            client.get(
                "/internal/cleanup", headers={"Authorization": "Bearer wrong"}
            ).status_code
            == 401
        )

        # At +3600 + 1800 + 60 = t0 + 5460: s1 expired 1860s ago (<3600s), s2 expired 60s ago -> 0 cleaned
        clock.advance(3660)
        r_early = client.get(
            "/internal/cleanup",
            headers={"Authorization": "Bearer super-secret-cron-token-1234"},
        )
        assert r_early.status_code == 200
        assert r_early.json()["cleaned_count"] == 0

        # Advance 1800s more -> s1 expired 3660s ago (>3600s), s2 expired 1860s ago (<3600s) -> only s1 cleaned!
        clock.advance(1800)
        r_one = client.post(
            "/internal/cleanup",
            headers={"X-Cron-Secret": "super-secret-cron-token-1234"},
        )
        assert r_one.status_code == 200
        assert r_one.json()["cleaned_count"] == 1

        repo = app.state.runtime_service.repository
        rec1 = repo.get(s1)
        rec2 = repo.get(s2)
        assert rec1 is not None and rec1.sim_state_json is None and rec1.owner_token_hash is None
        assert rec2 is not None and rec2.sim_state_json is not None and rec2.owner_token_hash is not None


# ---------------------------------------------------------------------------
# 6. Production config validation guardrails
# ---------------------------------------------------------------------------


def test_production_config_validation_failures(tmp_path: Path) -> None:
    # 1. Production refuses SQLite
    with pytest.raises(RuntimeConfigurationError, match="SQLite"):
        create_app(
            Settings(
                labs_dir=settings.labs_dir,
                environment="production",
                database_url=f"sqlite:///{tmp_path / 'bad.db'}",
                runtime_driver="simulator",
                cors_origins=["https://netlab.example.com"],
                flag_hmac_secret="z" * 32,
            )
        )

    # 2. Production refuses default or short HMAC secret
    with pytest.raises(RuntimeConfigurationError, match="NETLAB_FLAG_HMAC_SECRET"):
        create_app(
            Settings(
                labs_dir=settings.labs_dir,
                environment="production",
                database_url="postgresql://user:pass@localhost:5432/db",
                runtime_driver="simulator",
                cors_origins=["https://netlab.example.com"],
                flag_hmac_secret=DEFAULT_DEV_HMAC_SECRET,
            )
        )

    with pytest.raises(RuntimeConfigurationError, match="NETLAB_FLAG_HMAC_SECRET"):
        create_app(
            Settings(
                labs_dir=settings.labs_dir,
                environment="production",
                database_url="postgresql://user:pass@localhost:5432/db",
                runtime_driver="simulator",
                cors_origins=["https://netlab.example.com"],
                flag_hmac_secret="too-short",
            )
        )

    # 3. Production refuses wildcard CORS
    with pytest.raises(RuntimeConfigurationError, match="Wildcard"):
        create_app(
            Settings(
                labs_dir=settings.labs_dir,
                environment="production",
                database_url="postgresql://user:pass@localhost:5432/db",
                runtime_driver="simulator",
                cors_origins=["*"],
                flag_hmac_secret="z" * 32,
            )
        )

    # 4. Production refuses dev_stub runtime
    with pytest.raises(RuntimeConfigurationError, match="dev_stub"):
        create_app(
            Settings(
                labs_dir=settings.labs_dir,
                environment="production",
                database_url="postgresql://user:pass@localhost:5432/db",
                runtime_driver="dev_stub",
                cors_origins=["https://netlab.example.com"],
                flag_hmac_secret="z" * 32,
            )
        )


# ---------------------------------------------------------------------------
# 7. Command endpoint auth, ownership, size limits, and durable rate limits
# ---------------------------------------------------------------------------


def test_command_auth_ownership_size_limits_and_rate_limits(tmp_path: Path) -> None:
    app = create_app(
        _sqlite_settings(
            tmp_path,
            db_name="limits.db",
            rate_limit_enabled=True,
            rate_limit_command_per_minute=4,
            max_command_length=20,
            max_request_body_bytes=512,
        )
    )
    with TestClient(app) as client:
        res = client.post("/api/sessions", json={"lab_id": "etherchannel-vlan-routing"})
        sid = res.json()["session_id"]
        token = res.json()["session_token"]
        headers = {"X-Session-Token": token}

        # Unauthenticated / wrong owner -> 403
        unauth = TestClient(app)
        assert (
            unauth.post(
                f"/api/sessions/{sid}/nodes/SW1/command",
                json={"command": "enable", "terminal_context": {}},
            ).status_code
            == 403
        )

        # Oversized command string (> 20 chars) -> 400
        assert (
            client.post(
                f"/api/sessions/{sid}/nodes/SW1/command",
                json={"command": "show running-config all extra long", "terminal_context": {}},
                headers=headers,
            ).status_code
            == 400
        )

        # Oversized request body (> 512 bytes) -> 413
        big_body = '{"command":"' + ("a" * 600) + '","terminal_context":{}}'
        assert (
            client.post(
                f"/api/sessions/{sid}/nodes/SW1/command",
                content=big_body.encode("utf-8"),
                headers={**headers, "Content-Type": "application/json"},
            ).status_code
            == 413
        )

        # Durable rate limit: limit=4 -> (1) oversized 400 + (2) enable + (3) show vlan brief + (4) show version -> 5th hits 429
        # Note: oversized body (413) is rejected by middleware before the rate-limit check.
        assert (
            client.post(
                f"/api/sessions/{sid}/nodes/SW1/command",
                json={"command": "enable", "terminal_context": {}},
                headers=headers,
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/sessions/{sid}/nodes/SW1/command",
                json={"command": "show vlan brief", "terminal_context": {}},
                headers=headers,
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/sessions/{sid}/nodes/SW1/command",
                json={"command": "show version", "terminal_context": {}},
                headers=headers,
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/sessions/{sid}/nodes/SW1/command",
                json={"command": "show ip interface brief", "terminal_context": {}},
                headers=headers,
            ).status_code
            == 429
        )
