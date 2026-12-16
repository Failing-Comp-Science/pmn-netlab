from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings, settings
from app.main import create_app


def _test_app(tmp_path: Path, **overrides) -> TestClient:
    cfg = Settings(
        labs_dir=settings.labs_dir,
        database_url=f"sqlite:///{tmp_path / 'perf_test.db'}",
        environment="development",
        runtime_driver="simulator",
        flag_hmac_secret="perf-test-secret-0123456789abcdef",
        cors_origins=["https://pmn-netlab-frontend.vercel.app"],
        rate_limit_enabled=True,
        **overrides,
    )
    return TestClient(create_app(cfg))


def test_public_lab_detail_cache_headers_etag_and_no_session_or_solution_data(
    tmp_path: Path,
) -> None:
    with _test_app(tmp_path) as client:
        res1 = client.get("/api/labs/etherchannel-vlan-routing")
        assert res1.status_code == 200
        assert (
            res1.headers.get("cache-control")
            == "public, max-age=300, s-maxage=3600, stale-while-revalidate=86400"
        )
        etag = res1.headers.get("etag")
        assert etag and etag.startswith('"') and etag.endswith('"')

        # Public payload must contain no session identifiers, user tokens, or solution blocks
        body_text = res1.text
        data = res1.json()
        assert "solution" not in data
        assert "session_id" not in data
        assert "session_token" not in data
        assert "flag_released_at" not in body_text
        assert "NETLAB{" not in body_text

        # Zero DB queries for public lab detail & health checks (even with rate_limit_enabled=True)
        st_lab = res1.headers.get("server-timing", "")
        assert "total;dur=" in st_lab
        assert "db;dur=0.00" in st_lab

        # Conditional ETag request returns 304 with identical cache headers
        res_304 = client.get(
            "/api/labs/etherchannel-vlan-routing",
            headers={"If-None-Match": etag},
        )
        assert res_304.status_code == 304
        assert res_304.headers.get("etag") == etag
        assert (
            res_304.headers.get("cache-control")
            == "public, max-age=300, s-maxage=3600, stale-while-revalidate=86400"
        )


def test_health_does_not_touch_db_and_server_timing_contains_no_secrets(
    tmp_path: Path,
) -> None:
    with _test_app(tmp_path) as client:
        for path in ("/health", "/api/health"):
            res = client.get(path)
            assert res.status_code == 200
            st = res.headers.get("server-timing", "")
            assert "total;dur=" in st
            assert "db;dur=0.00" in st
            assert "engine;dur=" in st


def test_cors_preflight_max_age_and_session_snapshot_initial_state(
    tmp_path: Path,
) -> None:
    with _test_app(tmp_path) as client:
        pre = client.options(
            "/api/sessions",
            headers={
                "Origin": "https://pmn-netlab-frontend.vercel.app",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Content-Type, X-Session-Token",
            },
        )
        assert pre.status_code == 200
        assert pre.headers.get("access-control-allow-origin") == "https://pmn-netlab-frontend.vercel.app"
        assert pre.headers.get("access-control-max-age") == "7200"

        created = client.post(
            "/api/sessions",
            json={"lab_id": "etherchannel-vlan-routing"},
        )
        assert created.status_code == 201
        payload = created.json()
        assert payload["revision"] == 1
        assert payload["flag"] is None
        assert payload["server_time"] is not None
        assert payload["task_states"] is not None
        assert payload["task_states"]["total_tasks"] == 6
        assert payload["task_states"]["completed_task_ids"] == []

        # Server-Timing must never leak tokens or session IDs
        st = created.headers.get("server-timing", "")
        assert "total;dur=" in st
        assert "db;dur=" in st
        assert payload["session_token"] not in st
        assert payload["session_id"] not in st

        # GET /api/sessions/{id} also includes initial task_states & revision
        fetched = client.get(
            f"/api/sessions/{payload['session_id']}",
            headers={"X-Session-Token": payload["session_token"]},
        )
        assert fetched.status_code == 200
        f_json = fetched.json()
        assert f_json["revision"] == 1
        assert f_json["task_states"]["total_tasks"] == 6
        assert json.loads(fetched.text)["flag"] is None
