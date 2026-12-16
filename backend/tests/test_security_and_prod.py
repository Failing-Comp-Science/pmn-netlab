from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from app.config import Settings, settings
from app.logging_config import JsonLogFormatter
from app.main import create_app
from app.runtime.base import ProvisionSessionSpec
from app.runtime.containerlab_adapter import ContainerlabAdapter
from app.services.lab_loader import load_all_labs
from app.services.rate_limiter import SlidingWindowRateLimiter


class FakeClock:
    def __init__(self, initial: float = 100.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_sliding_window_rate_limiter() -> None:
    clock = FakeClock()
    limiter = SlidingWindowRateLimiter(clock=clock, window_seconds=60.0)

    assert limiter.check("ip1", 2) == (True, 0)
    clock.advance(10)
    assert limiter.check("ip1", 2) == (True, 0)

    allowed, retry_after = limiter.check("ip1", 2)
    assert allowed is False
    assert retry_after == 50

    clock.advance(51)
    assert limiter.check("ip1", 2) == (True, 0)


def test_anonymous_session_ownership_and_per_client_cap(tmp_path: Path) -> None:
    test_settings = Settings(
        labs_dir=settings.labs_dir,
        database_url=f"sqlite:///{tmp_path / 'sec.db'}",
        runtime_driver="dev_stub",
        max_concurrent_sessions=5,
        max_sessions_per_client=1,
        rate_limit_enabled=False,
    )
    app = create_app(test_settings)

    with TestClient(app) as client_a:
        client_b = TestClient(app)
        res_a = client_a.post(
            "/api/sessions", json={"lab_id": "etherchannel-vlan-routing"}
        )
        assert res_a.status_code == 201
        assert "netlab_anon_id" in res_a.cookies
        sid_a = res_a.json()["session_id"]

        res_a2 = client_a.post(
            "/api/sessions", json={"lab_id": "etherchannel-vlan-routing"}
        )
        assert res_a2.status_code == 429

        assert client_b.get("/api/sessions").json() == []
        res_b = client_b.post(
            "/api/sessions", json={"lab_id": "etherchannel-vlan-routing"}
        )
        assert res_b.status_code == 201

        assert client_b.get(f"/api/sessions/{sid_a}").status_code == 403
        assert client_b.post(f"/api/sessions/{sid_a}/reset").status_code == 403
        assert client_b.delete(f"/api/sessions/{sid_a}").status_code == 403
        assert (
            client_b.post(
                f"/api/sessions/{sid_a}/flag", json={"flag": "NETLAB{test}"}
            ).status_code
            == 403
        )
        assert client_b.get(f"/api/sessions/{sid_a}/state").status_code == 403
        assert (
            client_b.post(
                f"/api/sessions/{sid_a}/nodes/SW1/command",
                json={"command": "show version", "terminal_context": {}},
            ).status_code
            == 403
        )


def test_http_rate_limiting_middleware(tmp_path: Path) -> None:
    test_settings = Settings(
        labs_dir=settings.labs_dir,
        database_url=f"sqlite:///{tmp_path / 'rl.db'}",
        runtime_driver="dev_stub",
        max_concurrent_sessions=10,
        max_sessions_per_client=10,
        rate_limit_enabled=True,
        rate_limit_session_create_per_minute=2,
        rate_limit_flag_per_minute=2,
    )
    app = create_app(test_settings)

    with TestClient(app) as client:
        r1 = client.post(
            "/api/sessions", json={"lab_id": "etherchannel-vlan-routing"}
        )
        r2 = client.post(
            "/api/sessions", json={"lab_id": "etherchannel-vlan-routing"}
        )
        r3 = client.post(
            "/api/sessions", json={"lab_id": "etherchannel-vlan-routing"}
        )
        assert r1.status_code == 201
        assert r2.status_code == 201
        assert r3.status_code == 429
        assert "Retry-After" in r3.headers

        sid = r1.json()["session_id"]
        f1 = client.post(f"/api/sessions/{sid}/flag", json={"flag": "a"})
        f2 = client.post(f"/api/sessions/{sid}/flag", json={"flag": "b"})
        f3 = client.post(f"/api/sessions/{sid}/flag", json={"flag": "c"})
        assert f1.status_code == 200
        assert f2.status_code == 200
        assert f3.status_code == 429


@pytest.mark.anyio
async def test_containerlab_resource_limits_and_network_isolation(
    tmp_path: Path,
) -> None:
    async def fake_runner(args: list[str], cwd: Path) -> tuple[int, str, str]:
        if "inspect" in args:
            return 0, json.dumps({"containers": []}), ""
        return 0, "ok", ""

    lab = load_all_labs(settings.labs_dir)["etherchannel-vlan-routing"].model_copy(
        deep=True
    )
    lab.runtime_port_mappings = {
        "SW1": {p: f"eth{i+1}" for i, p in enumerate(lab.nodes[0].logical_ports)},
        "SW2": {p: f"eth{i+1}" for i, p in enumerate(lab.nodes[1].logical_ports)},
        **{f"PC{i}": {"nic0": "eth1"} for i in range(1, 9)},
    }
    adapter = ContainerlabAdapter(
        workdir=tmp_path,
        runner=fake_runner,
        switch_cpu_limit=1.0,
        switch_memory_limit="1024m",
        host_cpu_limit=0.25,
        host_memory_limit="128m",
    )

    await adapter.provision_session(
        ProvisionSessionSpec(session_id="sess_one_1234", lab=lab)
    )
    await adapter.provision_session(
        ProvisionSessionSpec(session_id="sess_two_5678", lab=lab)
    )

    topo1 = yaml.safe_load(
        (tmp_path / "sess_one_1234" / "topology.clab.yml").read_text(encoding="utf-8")
    )
    topo2 = yaml.safe_load(
        (tmp_path / "sess_two_5678" / "topology.clab.yml").read_text(encoding="utf-8")
    )

    assert topo1["topology"]["nodes"]["SW1"]["cpu"] == 1.0
    assert topo1["topology"]["nodes"]["SW1"]["memory"] == "1024m"
    assert topo1["topology"]["nodes"]["PC1"]["cpu"] == 0.25
    assert topo1["topology"]["nodes"]["PC1"]["memory"] == "128m"

    assert topo1["mgmt"]["network"] != topo2["mgmt"]["network"]
    assert topo1["mgmt"]["ipv4-subnet"] != topo2["mgmt"]["ipv4-subnet"]
    assert topo1["mgmt"]["external-access"] is False
    assert topo2["mgmt"]["external-access"] is False


def test_json_log_formatter() -> None:
    formatter = JsonLogFormatter()
    record = logging.LogRecord(
        name="netlab.http",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="GET /health -> 200",
        args=(),
        exc_info=None,
    )
    record.method = "GET"
    record.status_code = 200
    parsed = json.loads(formatter.format(record))
    assert parsed["level"] == "INFO"
    assert parsed["method"] == "GET"
    assert parsed["status_code"] == 200
