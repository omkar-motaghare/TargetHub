import hashlib
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.models.agent_operation import AgentOperation
from app.models.file_transfer import FileTransfer, FileTransferQuotaUsage
from tests.helpers import agent_target, api_client, auth, open_session, reserve
from tests.test_file_transfer_api import _file_lab


@pytest.fixture(autouse=True)
def _https_transfer_callbacks(monkeypatch):
    monkeypatch.setattr(settings, "targethub_public_url", "https://hub.example")


def test_transfer_quotas_are_atomic_before_content_acceptance(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "file_transfer_dir", str(tmp_path / "quota-spool"))
    monkeypatch.setattr(settings, "file_transfer_global_max_active", 1)
    monkeypatch.setattr(settings, "file_transfer_user_max_active", 2)
    payload = b"abc"
    checksum = hashlib.sha256(payload).hexdigest()

    with api_client(tmp_path, monkeypatch) as (client, _session_factory):
        admin, alice, _bob, agent_id, _credential, session, target = _file_lab(client)
        capability = target["capabilities"][0]
        second_target = agent_target(
            client,
            admin,
            "FILE-BOARD-2",
            [
                {
                    "name": "SFTP files",
                    "capability_type": "sftp",
                    "agent_id": agent_id,
                    "resource_id": capability["resource_id"],
                }
            ],
        )
        second_reservation = reserve(client, alice, second_target["id"])
        second_session = open_session(
            client, alice, second_reservation["id"], "sftp"
        )
        barrier = threading.Barrier(3)

        def admit(current):
            barrier.wait()
            return client.post(
                f"/api/v1/sessions/{current['id']}/files/upload",
                json={
                    "path": "/fw.bin",
                    "size_bytes": len(payload),
                    "sha256": checksum,
                },
                headers=auth(alice),
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(admit, session), pool.submit(admit, second_session)]
            barrier.wait()
            responses = [future.result() for future in futures]
        assert sorted(response.status_code for response in responses) == [202, 429]

        winner = next(response for response in responses if response.status_code == 202)
        transfer_id = winner.json()["transfer_id"]
        too_much = client.put(
            f"/api/v1/sessions/{session['id']}/files/transfers/{transfer_id}/upload-content",
            content=payload + b"x",
            headers={**auth(alice), "Content-Type": "application/octet-stream"},
        )
        assert too_much.status_code in {409, 404}


def test_per_file_byte_and_checksum_limits_are_enforced(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "file_transfer_dir", str(tmp_path / "limit-spool"))
    monkeypatch.setattr(settings, "file_transfer_max_file_bytes", 4)
    monkeypatch.setattr(settings, "file_transfer_user_max_bytes", 4)
    monkeypatch.setattr(settings, "file_transfer_agent_max_bytes", 4)
    with api_client(tmp_path, monkeypatch) as (client, _session_factory):
        _admin, alice, _bob, _agent_id, _credential, session, _target = _file_lab(client)
        oversized = client.post(
            f"/api/v1/sessions/{session['id']}/files/upload",
            json={
                "path": "/large.bin",
                "size_bytes": 5,
                "sha256": hashlib.sha256(b"12345").hexdigest(),
            },
            headers=auth(alice),
        )
        assert oversized.status_code == 413

        reserved = client.post(
            f"/api/v1/sessions/{session['id']}/files/upload",
            json={
                "path": "/exact.bin",
                "size_bytes": 4,
                "sha256": hashlib.sha256(b"good").hexdigest(),
            },
            headers=auth(alice),
        )
        assert reserved.status_code == 202, reserved.text
        mismatch = client.put(
            f"/api/v1/sessions/{session['id']}/files/transfers/{reserved.json()['transfer_id']}/upload-content",
            content=b"evil",
            headers={**auth(alice), "Content-Type": "application/octet-stream"},
        )
        assert mismatch.status_code == 422


def test_download_reservation_and_sink_claim_are_idempotent_and_atomic(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "file_transfer_dir", str(tmp_path / "spool"))
    with api_client(tmp_path, monkeypatch) as (client, session_factory):
        _admin, alice, _bob, _agent_id, credential, session, _target = _file_lab(client)
        started = client.post(
            f"/api/v1/sessions/{session['id']}/files/download",
            json={"path": "/atomic.bin"},
            headers=auth(alice),
        )
        assert started.status_code == 202
        transfer_id = started.json()["transfer_id"]
        with session_factory() as db:
            transfer = db.get(FileTransfer, transfer_id)
            operation = db.get(AgentOperation, transfer.operation_id)
            sink_url = operation.params["sink_url"]

        barrier = threading.Barrier(3)

        def reserve_sink():
            barrier.wait()
            return client.post(
                sink_url, json={"size_bytes": 10}, headers=auth(credential)
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(reserve_sink), pool.submit(reserve_sink)]
            barrier.wait()
            reservations = [future.result() for future in futures]
        assert [response.status_code for response in reservations] == [200, 200]

        with session_factory() as db:
            transfer = db.get(FileTransfer, transfer_id)
            assert transfer.reserved_bytes == 10
            quotas = db.scalars(select(FileTransferQuotaUsage)).all()
            assert all(row.reserved_bytes == 10 for row in quotas[:])

        barrier = threading.Barrier(3)

        def write_sink(payload):
            barrier.wait()
            return client.put(
                sink_url,
                content=payload,
                headers={
                    **auth(credential),
                    "Content-Type": "application/octet-stream",
                },
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(write_sink, b"0123456789"),
                pool.submit(write_sink, b"abcdefghij"),
            ]
            barrier.wait()
            writes = [future.result() for future in futures]
        assert sorted(response.status_code for response in writes) == [200, 409]
        with session_factory() as db:
            transfer = db.get(FileTransfer, transfer_id)
            assert transfer.state == "ready"
            assert transfer.actual_bytes == 10
