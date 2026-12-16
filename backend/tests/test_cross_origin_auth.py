from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, settings
from app.main import create_app, redact_query_string
from app.runtime.base import RuntimeConfigurationError


class MutableUtcClock:
    def __init__(self, initial: datetime | None = None) -> None:
        self.now = initial or datetime(2026, 12, 15, 12, 0, 0)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now = self.now + timedelta(seconds=seconds)


def _make_settings(
    tmp_path: Path,
    *,
    cors_origins: list[str] | None = None,
    cors_origin_regex: str | None = None,
) -> Settings:
    return Settings(
        labs_dir=settings.labs_dir,
        database_url=f"sqlite:///{tmp_path / 'cross_origin.db'}",
        runtime_driver="dev_stub",
        cors_origins=cors_origins
        if cors_origins is not None
        else ["https://netlab.example.com"],
        cors_origin_regex=cors_origin_regex,
        rate_limit_enabled=False,
    )


def test_wildcard_cors_with_credentials_rejected_at_startup(tmp_path: Path) -> None:
    bad_settings = _make_settings(tmp_path, cors_origins=["*"])
    with pytest.raises(RuntimeConfigurationError, match="Wildcard"):
        create_app(bad_settings)


def test_cors_allows_configured_origin_and_rejects_unlisted_and_preview_by_default(
    tmp_path: Path,
) -> None:
    app = create_app(_make_settings(tmp_path))
    with TestClient(app) as client:
        allowed_preflight = client.options(
            "/api/labs",
            headers={
                "Origin": "https://netlab.example.com",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "X-Session-Token,Content-Type",
            },
        )
        assert allowed_preflight.status_code == 200
        assert (
            allowed_preflight.headers.get("access-control-allow-origin")
            == "https://netlab.example.com"
        )
        assert (
            allowed_preflight.headers.get("access-control-allow-credentials")
            == "true"
        )

        rejected_get = client.get(
            "/api/labs", headers={"Origin": "https://evil.example.com"}
        )
        assert rejected_get.status_code == 200
        assert "access-control-allow-origin" not in rejected_get.headers

        preview_rejected = client.get(
            "/api/labs",
            headers={"Origin": "https://netlab-pr-42.vercel.app"},
        )
        assert "access-control-allow-origin" not in preview_rejected.headers

    # Opt-in preview regex only allows matching preview origins when configured
    preview_app = create_app(
        _make_settings(
            tmp_path,
            cors_origin_regex=r"^https://netlab-[a-z0-9-]+\.vercel\.app$",
        )
    )
    with TestClient(preview_app) as p_client:
        ok_preview = p_client.get(
            "/api/labs",
            headers={"Origin": "https://netlab-pr-42.vercel.app"},
        )
        assert (
            ok_preview.headers.get("access-control-allow-origin")
            == "https://netlab-pr-42.vercel.app"
        )
        bad_preview = p_client.get(
            "/api/labs",
            headers={"Origin": "https://other-project.vercel.app"},
        )
        assert "access-control-allow-origin" not in bad_preview.headers


def test_session_uuid_alone_does_not_prove_ownership_and_cross_origin_token_works(
    tmp_path: Path,
) -> None:
    app = create_app(_make_settings(tmp_path))
    with TestClient(app) as creator_client:
        create_res = creator_client.post(
            "/api/sessions", json={"lab_id": "etherchannel-vlan-routing"}
        )
        assert create_res.status_code == 201
        data = create_res.json()
        sid = data["session_id"]
        token = data["session_token"]
        assert isinstance(token, str) and len(token) >= 32

        # Subsequent GET never leaks the capability token again
        get_res = creator_client.get(f"/api/sessions/{sid}")
        assert get_res.status_code == 200
        assert get_res.json().get("session_token") is None

    # Completely cookieless cross-origin client attempting access with UUID only -> 403
    unauth_client = TestClient(app)
    assert unauth_client.get(f"/api/sessions/{sid}").status_code == 403
    assert unauth_client.get(f"/api/sessions/{sid}/state").status_code == 403
    assert unauth_client.get(f"/api/sessions/{sid}/tasks").status_code == 403
    assert unauth_client.post(f"/api/sessions/{sid}/reset").status_code == 403
    assert (
        unauth_client.post(
            f"/api/sessions/{sid}/flag", json={"flag": "NETLAB{fake}"}
        ).status_code
        == 403
    )
    assert (
        unauth_client.post(
            f"/api/sessions/{sid}/nodes/SW1/command",
            json={"command": "show vlan brief", "terminal_context": {}},
        ).status_code
        == 403
    )

    # Wrong token is rejected even on GET
    assert (
        unauth_client.get(
            f"/api/sessions/{sid}",
            headers={"X-Session-Token": "wrong-token"},
        ).status_code
        == 403
    )
    assert (
        unauth_client.get(
            f"/api/sessions/{sid}/state",
            headers={"X-Session-Token": "wrong-token"},
        ).status_code
        == 403
    )

    # Valid cross-origin X-Session-Token works cleanly with zero cookies
    cross_client = TestClient(app)
    auth_headers = {"X-Session-Token": token}
    snap = cross_client.get(f"/api/sessions/{sid}", headers=auth_headers)
    assert snap.status_code == 200
    assert snap.json()["session_id"] == sid

    state_res = cross_client.get(f"/api/sessions/{sid}/state", headers=auth_headers)
    assert state_res.status_code == 200
    assert state_res.json()["session_id"] == sid

    # Passing token via query string instead of header does NOT authenticate
    assert (
        cross_client.get(f"/api/sessions/{sid}/state?session_token={token}").status_code
        == 403
    )


def test_http_query_and_token_log_redaction(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app = create_app(_make_settings(tmp_path))

    assert (
        redact_query_string("ticket=secret123&foo=bar&token=abc")
        == "ticket=[REDACTED]&foo=bar&token=[REDACTED]"
    )

    with TestClient(app) as client:
        r1 = client.post(
            "/api/sessions", json={"lab_id": "etherchannel-vlan-routing"}
        )
        sid_1 = r1.json()["session_id"]
        tok_1 = r1.json()["session_token"]

    cross = TestClient(app)
    capsys.readouterr()
    res = cross.get(
        f"/api/sessions/{sid_1}/state?token={tok_1}&foo=bar",
        headers={"X-Session-Token": tok_1},
    )
    assert res.status_code == 200

    http_log_lines = [
        line
        for line in capsys.readouterr().out.splitlines()
        if "[netlab.http]" in line
    ]
    assert http_log_lines
    assert all(tok_1 not in line for line in http_log_lines)
    assert any("token=[REDACTED]" in line for line in http_log_lines)


def test_expired_session_rejects_rest_and_command(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path))
    clock = MutableUtcClock()
    app.state.runtime_service._utc_clock = clock

    with TestClient(app) as client:
        res = client.post(
            "/api/sessions", json={"lab_id": "etherchannel-vlan-routing"}
        )
        sid = res.json()["session_id"]
        token = res.json()["session_token"]

    cross = TestClient(app)
    headers = {"X-Session-Token": token}

    # Advance past 1-hour (3600s) active limit
    clock.advance(3601)

    assert cross.get(f"/api/sessions/{sid}/state", headers=headers).status_code == 410
    assert cross.get(f"/api/sessions/{sid}/tasks", headers=headers).status_code == 410
    assert (
        cross.post(
            f"/api/sessions/{sid}/reset", headers=headers
        ).status_code
        == 410
    )
    assert (
        cross.post(
            f"/api/sessions/{sid}/nodes/SW1/command",
            json={"command": "show vlan brief", "terminal_context": {}},
            headers=headers,
        ).status_code
        == 410
    )
