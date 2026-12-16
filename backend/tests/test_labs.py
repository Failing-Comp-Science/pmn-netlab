from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.routers.labs import get_labs_dir
from app.schemas.lab import LabDefinition
from app.services.lab_loader import LabLoaderError, load_all_labs, load_lab_file

client = TestClient(app)


def _minimal_valid_payload() -> dict:
    return {
        "schema_version": 2,
        "metadata": {
            "id": "sample-lab",
            "title": "Sample Lab",
            "objective": "Verify basic connectivity.",
        },
        "nodes": [
            {
                "name": "SW1",
                "type": "cisco_switch",
                "image": "cisco-switch-unverified",
                "logical_ports": ["host_pc1"],
            },
            {
                "name": "PC1",
                "type": "lab_pc",
                "image": "netlab-lab-pc",
                "logical_ports": ["nic0"],
                "addressing": {
                    "ip": "192.168.10.11",
                    "prefix_len": 24,
                    "gateway": "192.168.10.1",
                    "target_vlan": 10,
                },
            },
        ],
        "links": [
            {
                "endpoints": [
                    {"node": "SW1", "port": "host_pc1"},
                    {"node": "PC1", "port": "nic0"},
                ]
            }
        ],
        "bootstrap_configs": {"SW1": "hostname SW1\n"},
        "tasks": [
            {
                "id": "task-1",
                "title": "Check hostname",
                "checks": [
                    {
                        "device": "SW1",
                        "command": "show running-config | include hostname",
                        "expected": "hostname SW1",
                    }
                ],
            }
        ],
        "flag": {"template": "NETLAB{sample_{hmac}}", "hmac_length": 12},
    }


def test_first_lab_yaml_loads_and_validates() -> None:
    labs = load_all_labs(settings.labs_dir)
    assert "etherchannel-vlan-routing" in labs

    lab = labs["etherchannel-vlan-routing"]
    assert lab.metadata.title == "EtherChannel + VLANs + Inter-VLAN routing"
    assert lab.active_duration_seconds == 3600
    assert len(lab.nodes) == 10
    assert len(lab.links) == 10
    assert sum(1 for link in lab.links if link.port_channel == "Po1") == 2
    assert len(lab.tasks) == 6
    assert lab.unresolved_runtime_ports()  # Intentionally unresolved until appliance check
    assert lab.flag.rendered_length() == 28
    assert len(lab.flag.placeholder_pattern()) == 28


def test_schema_rejects_unknown_link_node() -> None:
    payload = _minimal_valid_payload()
    payload["links"][0]["endpoints"][1]["node"] = "NO_SUCH_NODE"
    with pytest.raises(Exception, match="NO_SUCH_NODE"):
        LabDefinition.model_validate(payload)


def test_schema_rejects_unknown_check_device() -> None:
    payload = _minimal_valid_payload()
    payload["tasks"][0]["checks"][0]["device"] = "R99"
    with pytest.raises(Exception, match="R99"):
        LabDefinition.model_validate(payload)


def test_schema_rejects_invalid_regex() -> None:
    payload = _minimal_valid_payload()
    payload["tasks"][0]["checks"][0] = {
        "device": "SW1",
        "command": "show version",
        "regex": "[unclosed",
    }
    with pytest.raises(Exception, match="Invalid regex"):
        LabDefinition.model_validate(payload)


def test_schema_rejects_check_without_regex_or_expected() -> None:
    payload = _minimal_valid_payload()
    payload["tasks"][0]["checks"][0] = {
        "device": "SW1",
        "command": "show version",
    }
    with pytest.raises(Exception, match="at least one"):
        LabDefinition.model_validate(payload)


def test_schema_rejects_flag_without_hmac_placeholder() -> None:
    payload = _minimal_valid_payload()
    payload["flag"] = {"template": "NETLAB{static_flag}"}
    with pytest.raises(Exception, match="hmac"):
        LabDefinition.model_validate(payload)


def test_schema_rejects_duplicate_node_names() -> None:
    payload = _minimal_valid_payload()
    payload["nodes"].append(
        {"name": "SW1", "type": "cisco_switch", "image": "cisco-switch-unverified"}
    )
    with pytest.raises(Exception, match="Duplicate node name"):
        LabDefinition.model_validate(payload)


def test_loader_raises_on_invalid_yaml_file(tmp_path: Path) -> None:
    bad_file = tmp_path / "lab.yaml"
    bad_file.write_text("metadata: [unclosed", encoding="utf-8")
    with pytest.raises(LabLoaderError):
        load_lab_file(bad_file)


def test_list_labs_endpoint() -> None:
    response = client.get("/api/labs")
    assert response.status_code == 200
    data = response.json()
    match = next(
        (item for item in data if item["id"] == "etherchannel-vlan-routing"),
        None,
    )
    assert match is not None
    assert match["node_count"] == 10
    assert match["task_count"] == 6
    assert match["active_duration_seconds"] == 3600


def test_get_lab_detail_endpoint_hides_solution() -> None:
    response = client.get("/api/labs/etherchannel-vlan-routing")
    assert response.status_code == 200
    data = response.json()
    assert data["metadata"]["id"] == "etherchannel-vlan-routing"
    assert len(data["nodes"]) == 10
    assert len(data["links"]) == 10
    assert len(data["tasks"]) == 6
    assert data["active_duration_seconds"] == 3600
    assert data["flag_length"] == 28
    assert "flag" not in data
    assert "solution" not in data


def test_get_lab_not_found() -> None:
    response = client.get("/api/labs/does-not-exist")
    assert response.status_code == 404
    assert response.json()["detail"] == "Lab 'does-not-exist' not found"

    truncated = client.get("/api/labs/etherchannel-vlan-routin")
    assert truncated.status_code == 404
    assert truncated.json()["detail"] == "Lab 'etherchannel-vlan-routin' not found"


def test_get_lab_trailing_slash_returns_200_without_redirect() -> None:
    response = client.get("/api/labs/etherchannel-vlan-routing/", follow_redirects=False)
    assert response.status_code == 200
    assert response.json()["metadata"]["id"] == "etherchannel-vlan-routing"


@pytest.mark.parametrize(
    "suffix",
    ["g", "s", "l", "a", "b", "0", "1", "y", "m"],
)
def test_opaque_lab_id_exact_match_for_commonly_stripped_chars(
    tmp_path: Path, suffix: str
) -> None:
    import yaml

    lab_id = f"opaque-test-{suffix}"
    payload = _minimal_valid_payload()
    payload["metadata"]["id"] = lab_id
    lab_dir = tmp_path / lab_id
    lab_dir.mkdir()
    (lab_dir / "lab.yaml").write_text(yaml.safe_dump(payload), encoding="utf-8")

    app.dependency_overrides[get_labs_dir] = lambda: tmp_path
    try:
        exact_res = client.get(f"/api/labs/{lab_id}")
        assert exact_res.status_code == 200
        assert exact_res.json()["metadata"]["id"] == lab_id

        truncated_id = lab_id[:-1]
        truncated_res = client.get(f"/api/labs/{truncated_id}")
        assert truncated_res.status_code == 404
        assert truncated_res.json()["detail"] == f"Lab '{truncated_id}' not found"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize(
    "candidate",
    [
        "etherchannel-vlan-routing%20",
        "etherchannel-vlan-routing%09",
        "etherchannel-vlan-routing%0A",
        "etherchannel-vlan-routing%0D",
        "etherchannel-vlan-routing-",
        "etherchannel-vlan-routing_",
        "etherchannel-vlan-routing.",
        "etherchannel-vlan-routing.yaml",
    ],
)
def test_get_lab_does_not_strip_trailing_chars_from_request(candidate: str) -> None:
    response = client.get(f"/api/labs/{candidate}")
    assert response.status_code == 404


def test_get_lab_by_id_opaque_whitespace_and_punctuation_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import lab_loader

    sentinel = LabDefinition.model_validate(_minimal_valid_payload())
    for ch in (" ", "\t", "\n", "\r", "\x0b", "\x0c", "/", "\\", ".", "-", "_", "g"):
        key = f"sample-lab{ch}"
        monkeypatch.setattr(lab_loader, "load_all_labs", lambda _dir, k=key: {k: sentinel})
        assert lab_loader.get_lab_by_id(Path("."), key) is sentinel
        assert lab_loader.get_lab_by_id(Path("."), "sample-lab") is None


def test_list_labs_returns_500_on_corrupt_lab(tmp_path: Path) -> None:
    broken_dir = tmp_path / "broken-lab"
    broken_dir.mkdir()
    (broken_dir / "lab.yaml").write_text("metadata:\n  id: broken\n", encoding="utf-8")

    app.dependency_overrides[get_labs_dir] = lambda: tmp_path
    try:
        response = client.get("/api/labs")
        assert response.status_code == 500
    finally:
        app.dependency_overrides.clear()
