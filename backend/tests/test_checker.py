from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings, settings
from app.main import create_app
from app.schemas.lab import TaskCheck
from app.services.flag_service import generate_session_flag, verify_session_flag
from app.services.lab_loader import load_all_labs
from app.services.task_checker import evaluate_check


def test_evaluate_check_regex_and_expected() -> None:
    check = TaskCheck(
        device="SW1",
        command="show vlan brief",
        regex=r"^10\s+SALES\s+active",
        expected="active",
        flags=["MULTILINE"],
    )
    assert evaluate_check("10   SALES   active\n", check) is True
    assert evaluate_check("10   SALES   suspended\n", check) is False


def test_hmac_flag_is_unique_per_session_and_validates() -> None:
    lab = load_all_labs(settings.labs_dir)["etherchannel-vlan-routing"]
    flag_a = generate_session_flag("session-aaa", lab, "secret-key")
    flag_b = generate_session_flag("session-bbb", lab, "secret-key")
    assert flag_a != flag_b
    assert len(flag_a) == lab.flag.rendered_length()
    assert verify_session_flag(flag_a, "session-aaa", lab, "secret-key") is True
    assert verify_session_flag(flag_b, "session-aaa", lab, "secret-key") is False


def test_dev_stub_never_unlocks_tasks_or_releases_flag(tmp_path: Path) -> None:
    test_settings = Settings(
        labs_dir=settings.labs_dir,
        database_url=f"sqlite:///{tmp_path / 'checker.db'}",
        runtime_driver="dev_stub",
        flag_hmac_secret="unit-test-secret",
    )
    app = create_app(test_settings)
    lab = load_all_labs(settings.labs_dir)["etherchannel-vlan-routing"]

    with TestClient(app) as client:
        created = client.post(
            "/api/sessions", json={"lab_id": "etherchannel-vlan-routing"}
        )
        sid = created.json()["session_id"]

        tasks = client.get(f"/api/sessions/{sid}/tasks?refresh=true").json()
        assert tasks["completed_task_ids"] == []
        assert tasks["total_tasks"] == 6
        assert tasks["all_passed"] is False
        assert tasks["flag"] is None

        real_hmac = generate_session_flag(sid, lab, "unit-test-secret")
        res = client.post(
            f"/api/sessions/{sid}/flag", json={"flag": real_hmac}
        ).json()
        assert res["valid"] is False
