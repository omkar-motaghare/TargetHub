"""Admin system overview (counts, configuration issues) and the DD power check."""

from __future__ import annotations

import sys
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.models.file_transfer import FileTransfer
from app.models.health_check import HealthCheck
from app.models.lab import WaitlistEntry
from app.models.reservation import Reservation
from app.models.session import TargetSession
from tests.helpers import api_client, auth, bootstrap, create_user, enroll_agent, heartbeat

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "simulators"))
import dd_mock_server  # noqa: E402

MAC = "AA:BB:CC:DD:EE:FF"


@pytest.fixture
def dd():
    state = dd_mock_server.DDState(MAC, nodes=1, endpoints=2, confirm_delay=0.05, api_key="k")
    server = dd_mock_server.serve("127.0.0.1", 0, state, quiet=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def dd_config(url, env="TH_TEST_DD_KEY"):
    return {
        "driver": "dd",
        "base_url": url,
        "hub_mac": MAC,
        "node_id": 1,
        "endpoint": 1,
        "api_key_env": env,
        "allow_insecure_http": True,
    }


def test_overview_counts_and_flags_misconfiguration(tmp_path, monkeypatch, dd):
    monkeypatch.delenv("TH_MISSING_KEY", raising=False)
    with api_client(tmp_path, monkeypatch) as (client, _db):
        admin = bootstrap(client)
        user = create_user(client, admin, "alice")
        agent_id, credential = enroll_agent(client, admin, "pi-1")
        resources = heartbeat(client, agent_id, credential, [
            {"resource_key": "/dev/ttyUSB0", "resource_type": "serial", "display_name": "uart", "metadata": {}}])
        response = client.post("/api/v1/targets", headers=auth(admin), json={
            "name": "B1", "capabilities": [
                {"name": "Console", "capability_type": "serial", "agent_id": agent_id,
                 "resource_id": resources["/dev/ttyUSB0"]},
                {"name": "Power", "capability_type": "power", "provider_config": dd_config(dd, "TH_MISSING_KEY")},
            ]})
        assert response.status_code == 201, response.text

        assert client.get("/api/v1/system/overview", headers=auth(user)).status_code == 403
        data = client.get("/api/v1/system/overview", headers=auth(admin)).json()
        assert data["targets"]["total"] == 1 and data["users"]["total"] == 2
        assert data["agents"] == {"total": 1, "online": 1, "disabled": 0}
        assert data["waitlist_waiting"] == 0
        assert data["waitlist_processing"] == 0
        assert data["waitlist_fulfilled"] == 0
        assert data["waitlist_cancelled"] == 0
        assert data["waitlist_expired"] == 0
        messages = [issue["message"] for issue in data["issues"]]
        assert any("TH_MISSING_KEY" in m and "B1 · Power" in m for m in messages), messages

        client.post(f"/api/v1/agents/{agent_id}/disable", headers=auth(admin))
        messages = [i["message"] for i in client.get("/api/v1/system/overview", headers=auth(admin)).json()["issues"]]
        assert any("is disabled" in m for m in messages), messages


def test_power_check_reports_dd_status_and_errors(tmp_path, monkeypatch, dd):
    monkeypatch.setenv("TH_TEST_DD_KEY", "k")
    with api_client(tmp_path, monkeypatch) as (client, _db):
        admin = bootstrap(client)
        ok = client.post("/api/v1/system/power-check", headers=auth(admin),
                         json={"provider_config": dd_config(dd)}).json()
        assert ok["success"] is True and ok["data"]["state"] == "off"

        monkeypatch.setenv("TH_TEST_DD_KEY", "wrong")
        bad = client.post("/api/v1/system/power-check", headers=auth(admin),
                          json={"provider_config": dd_config(dd)}).json()
        assert bad["success"] is False and "API key" in bad["message"]

        invalid = client.post("/api/v1/system/power-check", headers=auth(admin),
                              json={"provider_config": {**dd_config(dd), "hub_mac": "nope"}}).json()
        assert invalid["success"] is False and invalid["message"].startswith("Invalid configuration")


def test_overview_exposes_operational_counters(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, session_local):
        admin = bootstrap(client)
        create_user(client, admin, "alice")
        agent_id, credential = enroll_agent(client, admin, "pi-ops")
        resources = heartbeat(client, agent_id, credential, [
            {"resource_key": "/dev/ttyUSB0", "resource_type": "serial", "display_name": "uart", "metadata": {}}
        ])
        target = client.post(
            "/api/v1/targets",
            headers=auth(admin),
            json={
                "name": "OPS-1",
                "status": "maintenance",
                "capabilities": [
                    {
                        "name": "Console",
                        "capability_type": "serial",
                        "agent_id": agent_id,
                        "resource_id": resources["/dev/ttyUSB0"],
                    }
                ],
            },
        ).json()
        now = datetime.now(UTC)
        with session_local() as db:
            reservation = Reservation(
                id=str(uuid.uuid4()),
                target_id=target["id"],
                user_id="alice",
                starts_at=now - timedelta(minutes=1),
                ends_at=now + timedelta(minutes=5),
                status="active",
            )
            db.add(reservation)
            db.add(
                WaitlistEntry(
                    user_id="alice",
                    target_id=target["id"],
                    duration_minutes=30,
                    status="waiting",
                    created_at=now - timedelta(minutes=15),
                    expires_at=now + timedelta(hours=4),
                )
            )
            db.add(
                HealthCheck(
                    target_id=target["id"],
                    enabled=True,
                    boot_pattern="login:",
                    boot_timeout_seconds=10,
                    failure_threshold=2,
                    consecutive_failures=1,
                    maintenance_by_check=True,
                )
            )
            db.add_all(
                [
                    TargetSession(
                        id=str(uuid.uuid4()),
                        reservation_id=reservation.id,
                        target_id=target["id"],
                        user_id="alice",
                        capability_type="serial",
                        provider_key="serial-1",
                        status="active",
                        expires_at=now + timedelta(minutes=5),
                    ),
                    TargetSession(
                        id=str(uuid.uuid4()),
                        reservation_id=reservation.id,
                        target_id=target["id"],
                        user_id="alice",
                        capability_type="serial",
                        provider_key="serial-2",
                        status="active",
                        expires_at=now + timedelta(minutes=5),
                    ),
                ]
            )
            db.flush()
            db.add_all(
                [
                    FileTransfer(
                        id=str(uuid.uuid4()),
                        session_id=db.query(TargetSession).first().id,
                        user_id="alice",
                        agent_id=agent_id,
                        resource_id=resources["/dev/ttyUSB0"],
                        direction="upload",
                        state="ready",
                        spool_relative_path="ops/r.bin",
                        remote_path="/tmp/r.bin",
                        name="r.bin",
                        protocol="sftp",
                        reserved_bytes=10,
                        actual_bytes=10,
                        expires_at=now + timedelta(minutes=10),
                    ),
                    FileTransfer(
                        id=str(uuid.uuid4()),
                        session_id=db.query(TargetSession).order_by(TargetSession.created_at.desc()).first().id,
                        user_id="alice",
                        agent_id=agent_id,
                        resource_id=resources["/dev/ttyUSB0"],
                        direction="download",
                        state="receiving",
                        spool_relative_path="ops/d.bin",
                        remote_path="/tmp/d.bin",
                        name="d.bin",
                        protocol="ftp",
                        reserved_bytes=10,
                        actual_bytes=0,
                        expires_at=now + timedelta(minutes=10),
                    ),
                ]
            )
            db.commit()

        policy = client.get("/api/v1/settings/policy", headers=auth(admin)).json()
        policy["overview_waitlist_stale_minutes"] = 10
        assert client.put("/api/v1/settings/policy", json=policy, headers=auth(admin)).status_code == 200

        overview = client.get("/api/v1/system/overview", headers=auth(admin)).json()
        assert overview["reservations_ending_soon"] == 1
        assert overview["health_checks_enabled"] == 1
        assert overview["health_checks_failing"] == 1
        assert overview["targets_maintenance_by_check"] == 1
        assert overview["file_transfers_active"] == 2
        assert overview["file_transfers_ready"] == 1
        assert overview["waitlist_oldest_waiting_minutes"] is not None
        assert overview["waitlist_oldest_waiting_minutes"] >= 14
        assert any("Waitlist pressure is high" in issue["message"] for issue in overview["issues"])


def test_overview_reports_zero_ending_soon_when_warning_policy_is_disabled(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, session_local):
        admin = bootstrap(client)
        target = client.post("/api/v1/targets", headers=auth(admin), json={"name": "OPS-2"}).json()
        now = datetime.now(UTC)
        with session_local() as db:
            db.add(
                Reservation(
                    id=str(uuid.uuid4()),
                    target_id=target["id"],
                    user_id="admin",
                    starts_at=now - timedelta(minutes=1),
                    ends_at=now + timedelta(minutes=5),
                    status="active",
                )
            )
            db.commit()
        policy = client.get("/api/v1/settings/policy", headers=auth(admin)).json()
        policy["expiry_warning_minutes"] = 0
        assert client.put("/api/v1/settings/policy", json=policy, headers=auth(admin)).status_code == 200

        overview = client.get("/api/v1/system/overview", headers=auth(admin)).json()
        assert overview["reservations_ending_soon"] == 0


def test_overview_flags_ending_soon_pressure_and_supports_csv_export(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, session_local):
        admin = bootstrap(client)
        board_a = client.post("/api/v1/targets", headers=auth(admin), json={"name": "OPS-3"}).json()
        board_b = client.post("/api/v1/targets", headers=auth(admin), json={"name": "OPS-4"}).json()
        now = datetime.now(UTC)
        with session_local() as db:
            db.add_all(
                [
                    Reservation(
                        id=str(uuid.uuid4()),
                        target_id=board_a["id"],
                        user_id="admin",
                        starts_at=now - timedelta(minutes=2),
                        ends_at=now + timedelta(minutes=3),
                        status="active",
                    ),
                    Reservation(
                        id=str(uuid.uuid4()),
                        target_id=board_b["id"],
                        user_id="admin",
                        starts_at=now - timedelta(minutes=2),
                        ends_at=now + timedelta(minutes=4),
                        status="active",
                    ),
                ]
            )
            db.commit()
        policy = client.get("/api/v1/settings/policy", headers=auth(admin)).json()
        policy["expiry_warning_minutes"] = 15
        policy["overview_ending_soon_alert_count"] = 2
        assert client.put("/api/v1/settings/policy", json=policy, headers=auth(admin)).status_code == 200

        overview = client.get("/api/v1/system/overview", headers=auth(admin)).json()
        assert overview["reservations_ending_soon"] == 2
        assert any("Many reservations are ending soon" in issue["message"] for issue in overview["issues"])

        exported = client.get("/api/v1/system/overview.csv", headers=auth(admin))
        assert exported.status_code == 200
        assert exported.headers["content-type"].startswith("text/csv")
        assert "attachment" in exported.headers["content-disposition"]
        assert "reservations_ending_soon" in exported.text


def test_overview_issue_filters_and_issues_endpoint(tmp_path, monkeypatch):
    monkeypatch.delenv("TH_MISSING_KEY", raising=False)
    with api_client(tmp_path, monkeypatch) as (client, _db):
        admin = bootstrap(client)
        agent_id, credential = enroll_agent(client, admin, "pi-issues")
        resources = heartbeat(client, agent_id, credential, [
            {"resource_key": "/dev/ttyUSB0", "resource_type": "serial", "display_name": "uart", "metadata": {}}
        ])
        created = client.post("/api/v1/targets", headers=auth(admin), json={
            "name": "ISSUES-1", "capabilities": [
                {"name": "Console", "capability_type": "serial", "agent_id": agent_id,
                 "resource_id": resources["/dev/ttyUSB0"]},
                {"name": "Power", "capability_type": "power", "provider_config": dd_config("http://x", "TH_MISSING_KEY")},
            ]})
        assert created.status_code == 201
        disabled = client.post(f"/api/v1/agents/{agent_id}/disable", headers=auth(admin))
        assert disabled.status_code == 200

        errors_only = client.get("/api/v1/system/overview", params={"severity": "error", "issues_limit": 10}, headers=auth(admin)).json()
        assert errors_only["issue_counts"]["total"] >= 2
        assert all(item["severity"] == "error" for item in errors_only["issues"])

        one_issue = client.get("/api/v1/system/issues", params={"severity": "all", "offset": 0, "limit": 1}, headers=auth(admin)).json()
        assert one_issue["limit"] == 1 and one_issue["offset"] == 0
        assert one_issue["total"] >= 2
        assert len(one_issue["items"]) == 1
        assert one_issue["counts"]["total"] >= one_issue["total"]
