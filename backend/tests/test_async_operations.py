"""Hub-side Agent operation engine: async submission, cleanup on session end, claiming."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.models.agent_operation import AgentOperation
from app.repositories.agent_operation_repository import AgentOperationRepository
from tests.helpers import (
    FakeAgent,
    agent_target,
    api_client,
    auth,
    bootstrap,
    create_user,
    enroll_agent,
    heartbeat,
    open_session,
    reserve,
)

SERIAL = {
    "resource_key": "/dev/ttyTEST0",
    "resource_type": "serial",
    "display_name": "ttyTEST0",
    "metadata": {"path": "/dev/ttyTEST0", "baudrate": 115200},
}


def _lab(client):
    admin = bootstrap(client)
    alice = create_user(client, admin, "alice")
    agent_id, credential = enroll_agent(client, admin)
    ids = heartbeat(client, agent_id, credential, [SERIAL])
    target = agent_target(
        client,
        admin,
        "BOARD-ASYNC",
        [
            {
                "name": "Console",
                "capability_type": "serial",
                "agent_id": agent_id,
                "resource_id": ids["/dev/ttyTEST0"],
            },
        ],
    )
    reservation = reserve(client, alice, target["id"])
    return admin, alice, agent_id, credential, target, reservation


def _answer(operation: dict) -> dict:
    if operation["operation"] == "read":
        return {"success": True, "message": "ok", "data": {"data_text": "hi", "bytes_read": 2}}
    return {"success": True, "message": f"{operation['operation']} done", "data": {"state": "on"}}


def test_execute_with_wait_false_returns_202_and_status_endpoint_reports_result(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, _db):
        _admin, alice, agent_id, credential, _target, reservation = _lab(client)
        power = open_session(client, alice, reservation["id"], "serial")

        queued = client.post(
            f"/api/v1/sessions/{power['id']}/execute?wait=false",
            json={"operation": "write", "params": {"text": "ping"}},
            headers=auth(alice),
        )
        assert queued.status_code == 202, queued.text
        body = queued.json()
        assert body["status"] == "pending" and body["operation_id"]

        status_url = f"/api/v1/sessions/{power['id']}/operations/{body['operation_id']}"
        assert client.get(status_url, headers=auth(alice)).json()["status"] == "pending"

        with FakeAgent(client, agent_id, credential, _answer) as agent:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                state = client.get(status_url, headers=auth(alice)).json()
                if state["status"] == "completed":
                    break
                time.sleep(0.1)
        assert state["status"] == "completed", state
        assert state["message"] == "write done"
        assert agent.seen[0]["operation"] == "write"


def test_operation_status_is_private_to_session_owner(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, _db):
        admin, alice, _agent_id, _credential, _target, reservation = _lab(client)
        bob = create_user(client, admin, "bob")
        power = open_session(client, alice, reservation["id"], "serial")
        queued = client.post(
            f"/api/v1/sessions/{power['id']}/execute?wait=false",
            json={"operation": "write", "params": {"text": "x"}},
            headers=auth(alice),
        ).json()
        url = f"/api/v1/sessions/{power['id']}/operations/{queued['operation_id']}"
        assert client.get(url, headers=auth(bob)).status_code == 409
        assert client.get(url, headers=auth(admin)).status_code == 200


def test_closing_serial_session_queues_agent_cleanup_that_agent_still_receives(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, db_factory):
        _admin, alice, agent_id, credential, _target, reservation = _lab(client)
        serial = open_session(client, alice, reservation["id"], "serial")
        with FakeAgent(client, agent_id, credential, _answer) as agent:
            assert client.post(f"/api/v1/sessions/{serial['id']}/serial/open", headers=auth(alice)).status_code == 200
            closed = client.post(f"/api/v1/sessions/{serial['id']}/close", headers=auth(alice))
            assert closed.status_code == 200
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not any(
                op["operation"] == "close" and op["params"].get("cleanup") for op in agent.seen
            ):
                time.sleep(0.05)
        cleanup = [op for op in agent.seen if op["operation"] == "close"]
        assert cleanup and cleanup[0]["params"] == {"cleanup": True}
        assert cleanup[0]["session_id"] == serial["id"]


def test_releasing_reservation_queues_cleanup_for_its_serial_sessions(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, db_factory):
        _admin, alice, _agent_id, _credential, _target, reservation = _lab(client)
        serial = open_session(client, alice, reservation["id"], "serial")
        assert client.post(f"/api/v1/reservations/{reservation['id']}/release", headers=auth(alice)).status_code == 200
        with db_factory() as db:
            ops = list(db.scalars(select(AgentOperation)).all())
        assert [(op.session_id, op.operation, op.params) for op in ops] == [
            (serial["id"], "close", {"cleanup": True})
        ]


def test_regular_operations_for_closed_sessions_are_cancelled_not_dispatched(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, db_factory):
        _admin, alice, agent_id, credential, _target, reservation = _lab(client)
        power = open_session(client, alice, reservation["id"], "serial")
        queued = client.post(
            f"/api/v1/sessions/{power['id']}/execute?wait=false",
            json={"operation": "write", "params": {"text": "x"}},
            headers=auth(alice),
        ).json()
        client.post(f"/api/v1/sessions/{power['id']}/close", headers=auth(alice))
        polled = client.post(
            f"/api/v1/agents/{agent_id}/operations/poll",
            json={"wait_seconds": 0, "lease_seconds": 10},
            headers=auth(credential),
        )
        polled_operation = polled.json()["operation"]
        assert polled_operation is not None
        assert polled_operation["operation"] == "close"
        assert polled_operation["params"] == {"cleanup": True}
        status = client.get(
            f"/api/v1/sessions/{power['id']}/operations/{queued['operation_id']}", headers=auth(alice)
        ).json()
        assert status["status"] == "cancelled"


def test_poll_wakes_promptly_when_operation_is_queued(tmp_path, monkeypatch):
    """A long-poll must return as soon as work is queued, not at the end of its wait."""
    import threading

    with api_client(tmp_path, monkeypatch) as (client, _db):
        _admin, alice, agent_id, credential, _target, reservation = _lab(client)
        power = open_session(client, alice, reservation["id"], "serial")
        result: dict = {}

        def poll():
            started = time.monotonic()
            response = client.post(
                f"/api/v1/agents/{agent_id}/operations/poll",
                json={"wait_seconds": 10, "lease_seconds": 10},
                headers=auth(credential),
            )
            result["elapsed"] = time.monotonic() - started
            result["operation"] = response.json()["operation"]

        thread = threading.Thread(target=poll)
        thread.start()
        time.sleep(0.5)
        client.post(
            f"/api/v1/sessions/{power['id']}/execute?wait=false",
            json={"operation": "write", "params": {"text": "x"}},
            headers=auth(alice),
        )
        thread.join(timeout=15)
        assert result["operation"]["operation"] == "write"
        assert result["elapsed"] < 3


def test_expired_operation_claim_is_fenced_by_lease_generation(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, db_factory):
        _admin, alice, agent_id, _credential, _target, reservation = _lab(client)
        serial = open_session(client, alice, reservation["id"], "serial")
        queued = client.post(
            f"/api/v1/sessions/{serial['id']}/execute?wait=false",
            json={"operation": "open", "params": {}},
            headers=auth(alice),
        ).json()
        expired_at = datetime.now(UTC) - timedelta(seconds=1)
        with db_factory() as db:
            operation = db.get(AgentOperation, queued["operation_id"])
            assert operation is not None
            operation.status = "in_progress"
            operation.lease_expires_at = expired_at
            operation.params = {
                "transport": "terminal",
                "protocol": "ssh",
                "auth": {
                    "v": "1",
                    "nonce_b64": "once",
                    "ciphertext_b64": "once",
                },
            }
            db.commit()
            db.refresh(operation)
            stale_guard = AgentOperationRepository._claim_guard(operation)

        now = datetime.now(UTC)
        with db_factory() as db:
            dispatch = AgentOperationRepository(db).claim_next(
                agent_id=agent_id,
                now=now,
                lease_expires_at=now + timedelta(seconds=10),
                allowed_operations=["open"],
            )
        assert dispatch is not None
        assert dispatch.params["auth"]["nonce_b64"] == "once"

        with db_factory() as db:
            assert db.scalar(select(AgentOperation.id).where(stale_guard)) is None
            persisted = db.get(AgentOperation, queued["operation_id"])
            assert persisted is not None
            assert "auth" not in persisted.params
            assert persisted.lease_expires_at > expired_at


def test_concurrent_expired_claims_dispatch_auth_once(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, db_factory):
        _admin, alice, agent_id, _credential, _target, reservation = _lab(client)
        serial = open_session(client, alice, reservation["id"], "serial")
        queued = client.post(
            f"/api/v1/sessions/{serial['id']}/execute?wait=false",
            json={"operation": "open", "params": {}},
            headers=auth(alice),
        ).json()
        expired_at = datetime.now(UTC) - timedelta(seconds=1)
        with db_factory() as db:
            operation = db.get(AgentOperation, queued["operation_id"])
            assert operation is not None
            operation.status = "in_progress"
            operation.lease_expires_at = expired_at
            operation.params = {
                "transport": "terminal",
                "protocol": "ssh",
                "auth": {
                    "v": "1",
                    "nonce_b64": "once",
                    "ciphertext_b64": "once",
                },
            }
            db.commit()

        selected = threading.Barrier(2)

        class RacingRepository(AgentOperationRepository):
            @staticmethod
            def _claim_guard(operation):
                guard = AgentOperationRepository._claim_guard(operation)
                selected.wait(timeout=5)
                return guard

        claim_time = datetime.now(UTC)

        def claim():
            with db_factory() as db:
                return RacingRepository(db).claim_next(
                    agent_id=agent_id,
                    now=claim_time,
                    lease_expires_at=claim_time + timedelta(seconds=10),
                    allowed_operations=["open"],
                )

        with ThreadPoolExecutor(max_workers=2) as pool:
            dispatches = list(pool.map(lambda _index: claim(), range(2)))

        with_auth = [
            dispatch
            for dispatch in dispatches
            if dispatch is not None and "auth" in dispatch.params
        ]
        assert len(with_auth) == 1
        assert sum(dispatch is not None for dispatch in dispatches) == 1
        with db_factory() as db:
            persisted = db.get(AgentOperation, queued["operation_id"])
            assert persisted is not None
            assert "auth" not in persisted.params


def test_serial_read_accepts_wait_ms_and_rejects_out_of_range(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, _db):
        _admin, alice, agent_id, credential, _target, reservation = _lab(client)
        serial = open_session(client, alice, reservation["id"], "serial")
        with FakeAgent(client, agent_id, credential, _answer) as agent:
            read = client.get(
                f"/api/v1/sessions/{serial['id']}/serial/read?wait_ms=500", headers=auth(alice)
            )
            assert read.status_code == 200, read.text
        assert any(op["params"].get("wait_ms") == 500 for op in agent.seen if op["operation"] == "read")
        too_long = client.get(f"/api/v1/sessions/{serial['id']}/serial/read?wait_ms=9000", headers=auth(alice))
        assert too_long.status_code == 422
