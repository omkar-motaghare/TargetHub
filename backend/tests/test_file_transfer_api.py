import hashlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.core.config import settings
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


@pytest.fixture(autouse=True)
def _https_transfer_callbacks(monkeypatch):
    monkeypatch.setattr(settings, "targethub_public_url", "https://hub.example")


def _file_lab(client):
    admin = bootstrap(client)
    alice = create_user(client, admin, "alice-files")
    bob = create_user(client, admin, "bob-files")
    agent_id, credential = enroll_agent(client, admin, "files-agent")
    ids = heartbeat(
        client,
        agent_id,
        credential,
        [
            {
                "resource_key": "sftp:board",
                "resource_type": "sftp",
                "display_name": "Board files",
                "metadata": {},
            }
        ],
    )
    target = agent_target(
        client,
        admin,
        "FILE-BOARD",
        [
            {
                "name": "SFTP files",
                "capability_type": "sftp",
                "agent_id": agent_id,
                "resource_id": ids["sftp:board"],
            }
        ],
    )
    reservation = reserve(client, alice, target["id"])
    session = open_session(client, alice, reservation["id"], "sftp")
    return admin, alice, bob, agent_id, credential, session, target


def _wait(client, token, session_id, transfer_id, wanted):
    for _ in range(100):
        response = client.get(
            f"/api/v1/sessions/{session_id}/files/transfers/{transfer_id}",
            headers=auth(token),
        )
        assert response.status_code == 200, response.text
        if response.json()["status"] in wanted:
            return response.json()
        time.sleep(0.02)
    raise AssertionError("transfer did not become terminal")


def test_upload_binds_owner_streams_bytes_and_releases_quota(tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "file_transfer_dir", str(tmp_path / "spool"))
    seen = []
    with api_client(tmp_path, monkeypatch) as (client, session_factory):
        admin, alice, bob, agent_id, credential, session, _target = _file_lab(client)

        def handler(operation):
            seen.append(operation)
            if operation["operation"] == "upload":
                source = client.get(
                    operation["params"]["source_url"], headers=auth(credential)
                )
                assert source.content == b"firmware\x00bytes"
                return {
                    "success": True,
                    "message": "uploaded",
                    "data": {
                        "path": operation["params"]["path"],
                        "bytes": len(source.content),
                        "sha256": hashlib.sha256(source.content).hexdigest(),
                    },
                }
            return {"success": True, "message": "ok", "data": {}}

        with FakeAgent(client, agent_id, credential, handler):
            opened = client.post(
                f"/api/v1/sessions/{session['id']}/files/open",
                json={"username": "lab", "password": "never-persist-me"},
                headers=auth(alice),
            )
            assert opened.status_code == 200, opened.text
            payload = b"firmware\x00bytes"
            digest = hashlib.sha256(payload).hexdigest()
            reserved = client.post(
                f"/api/v1/sessions/{session['id']}/files/upload",
                json={"path": "/fw.bin", "size_bytes": len(payload), "sha256": digest},
                headers=auth(alice),
            )
            assert reserved.status_code == 202, reserved.text
            transfer_id = reserved.json()["transfer_id"]
            assert client.get(
                f"/api/v1/sessions/{session['id']}/files/transfers/{transfer_id}",
                headers=auth(bob),
            ).status_code == 404
            assert client.get(
                f"/api/v1/sessions/{session['id']}/files/transfers/{transfer_id}",
                headers=auth(admin),
            ).status_code == 404
            stored = client.put(
                f"/api/v1/sessions/{session['id']}/files/transfers/{transfer_id}/upload-content",
                content=payload,
                headers={**auth(alice), "Content-Type": "application/octet-stream"},
            )
            assert stored.status_code == 202, stored.text
            completed = _wait(
                client, alice, session["id"], transfer_id, {"completed", "failed"}
            )
            assert completed["status"] == "completed"

        assert all("never-persist-me" not in repr(item) for item in seen)
        with session_factory() as db:
            from app.models.agent_operation import AgentOperation

            persisted = db.query(AgentOperation).all()
            assert all(not item.params.get("auth") for item in persisted)


def test_download_claim_is_one_time_and_owner_bound(tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "file_transfer_dir", str(tmp_path / "spool"))
    data = b"one-time-download"
    with api_client(tmp_path, monkeypatch) as (client, _session_factory):
        admin, alice, bob, agent_id, credential, session, _target = _file_lab(client)

        def handler(operation):
            if operation["operation"] != "download":
                return {"success": True, "message": "ok", "data": {}}
            sink_url = operation["params"]["sink_url"]
            wrong_direction = sink_url.replace("/sink?", "/source?")
            assert client.get(wrong_direction, headers=auth(credential)).status_code == 403
            assert client.post(
                sink_url, json={"size_bytes": len(data)}
            ).status_code == 401
            reserved = client.post(
                sink_url, json={"size_bytes": len(data)}, headers=auth(credential)
            )
            assert reserved.status_code == 200, reserved.text
            stored = client.put(
                sink_url, content=data, headers={**auth(credential), "Content-Type": "application/octet-stream"}
            )
            assert stored.status_code == 200, stored.text
            return {
                "success": True,
                "message": "downloaded",
                "data": {
                    "path": operation["params"]["path"],
                    "bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                },
            }

        with FakeAgent(client, agent_id, credential, handler):
            started = client.post(
                f"/api/v1/sessions/{session['id']}/files/download",
                json={"path": "/report.bin"},
                headers=auth(alice),
            )
            assert started.status_code == 202, started.text
            transfer_id = started.json()["transfer_id"]
            assert _wait(
                client, alice, session["id"], transfer_id, {"ready", "failed"}
            )["status"] == "ready"
            assert client.get(
                f"/api/v1/sessions/{session['id']}/files/transfers/{transfer_id}",
                headers=auth(bob),
            ).status_code == 404
            assert client.get(
                f"/api/v1/sessions/{session['id']}/files/transfers/{transfer_id}",
                headers=auth(admin),
            ).status_code == 404

            barrier = threading.Barrier(3)

            def claim():
                barrier.wait()
                return client.get(
                    f"/api/v1/sessions/{session['id']}/files/transfers/{transfer_id}/content",
                    headers=auth(alice),
                )

            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(claim), pool.submit(claim)]
                barrier.wait()
                responses = [future.result() for future in futures]
            successes = [response for response in responses if response.status_code == 200]
            retries = [response for response in responses if response.status_code in {409, 410}]
            assert len(successes) == 1
            assert successes[0].content == data
            assert len(retries) == 1
            assert client.get(
                f"/api/v1/sessions/{session['id']}/files/transfers/{transfer_id}/content",
                headers=auth(alice),
            ).status_code in {409, 410}


def test_transfer_callbacks_reject_cleartext_before_authentication(tmp_path, monkeypatch):
    from app.models.agent_operation import AgentOperation
    from app.models.file_transfer import FileTransfer

    monkeypatch.setattr(settings, "file_transfer_dir", str(tmp_path / "spool"))
    with api_client(tmp_path, monkeypatch) as (client, session_factory):
        _admin, alice, _bob, _agent_id, credential, session, _target = _file_lab(client)
        started = client.post(
            f"/api/v1/sessions/{session['id']}/files/download",
            json={"path": "/cleartext.bin"},
            headers=auth(alice),
        )
        assert started.status_code == 202
        with session_factory() as db:
            transfer = db.get(FileTransfer, started.json()["transfer_id"])
            operation = db.get(AgentOperation, transfer.operation_id)
            sink_url = operation.params["sink_url"]
        cleartext = client.post(
            sink_url.replace("https://", "http://", 1),
            json={"size_bytes": 1},
            headers=auth(credential),
        )
        assert cleartext.status_code == 400


def test_successful_claim_survives_late_agent_completion(tmp_path, monkeypatch):
    from app.models.file_transfer import FileTransfer
    from app.services.file_transfer_service import FileTransferService

    monkeypatch.setattr(settings, "file_transfer_dir", str(tmp_path / "spool"))
    data = b"owned-content"
    with api_client(tmp_path, monkeypatch) as (client, session_factory):
        _admin, alice, _bob, _agent_id, credential, session, _target = _file_lab(client)

        def handler(operation):
            if operation["operation"] != "download":
                return {"success": True, "message": "ok", "data": {}}
            sink_url = operation["params"]["sink_url"]
            reserved = client.post(
                sink_url, json={"size_bytes": len(data)}, headers=auth(credential)
            )
            assert reserved.status_code == 200
            stored = client.put(
                sink_url,
                content=data,
                headers={
                    **auth(credential),
                    "Content-Type": "application/octet-stream",
                },
            )
            assert stored.status_code == 200
            return {
                "success": True,
                "message": "downloaded",
                "data": {
                    "bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                },
            }

        with FakeAgent(client, _agent_id, credential, handler):
            started = client.post(
                f"/api/v1/sessions/{session['id']}/files/download",
                json={"path": "/owned.bin"},
                headers=auth(alice),
            )
            transfer_id = started.json()["transfer_id"]
            assert _wait(
                client, alice, session["id"], transfer_id, {"ready", "failed"}
            )["status"] == "ready"

            with session_factory() as db:
                service = FileTransferService(db)
                transfer = db.get(FileTransfer, transfer_id)
                _transfer, path = service.claim_content(
                    session["id"], "alice-files", transfer_id
                )
                service.operation_completed(
                    db.get(FileTransfer, transfer_id),
                    success=True,
                    data={
                        "bytes": len(data),
                        "sha256": hashlib.sha256(data).hexdigest(),
                    },
                )
                assert db.get(FileTransfer, transfer_id).state == "claimed"
                assert path.exists()
                transfer = db.get(FileTransfer, transfer_id)
                service.terminate_transfer(
                    transfer, "completed", expected_states={"claimed"}
                )
            assert not path.exists()
