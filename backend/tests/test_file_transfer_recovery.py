import hashlib
import os
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.models.file_transfer import FileTransfer, FileTransferQuotaUsage
from app.services.file_transfer_service import FileTransferService
from tests.helpers import api_client, auth
from tests.test_file_transfer_api import _file_lab


@pytest.fixture(autouse=True)
def _https_transfer_callbacks(monkeypatch):
    monkeypatch.setattr(settings, "targethub_public_url", "https://hub.example")


def test_recovery_releases_expired_rows_and_removes_orphans(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "file_transfer_dir", str(tmp_path / "recovery-spool"))
    with api_client(tmp_path, monkeypatch) as (client, session_factory):
        _admin, alice, _bob, _agent_id, _credential, session, _target = _file_lab(client)
        data = b"data"
        reserved = client.post(
            f"/api/v1/sessions/{session['id']}/files/upload",
            json={
                "path": "/recover.bin",
                "size_bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            },
            headers=auth(alice),
        )
        assert reserved.status_code == 202
        transfer_id = reserved.json()["transfer_id"]
        spool = tmp_path / "recovery-spool"
        (spool / transfer_id / "incoming.part").write_bytes(b"partial")
        (spool / "unreferenced").mkdir()
        (spool / "unreferenced" / "incoming.ready").write_bytes(b"orphan")
        old = datetime.now().timestamp() - 120
        os.utime(spool / "unreferenced", (old, old))

        with session_factory() as db:
            transfer = db.get(FileTransfer, transfer_id)
            transfer.state = "receiving"
            transfer.expires_at = datetime.now(UTC) - timedelta(seconds=1)
            for quota in db.scalars(select(FileTransferQuotaUsage)).all():
                quota.reserved_bytes = 999
                quota.active_count = 9
            db.commit()

        with session_factory() as db:
            stats = FileTransferService(db).reconcile()
            assert stats["expired"] == 1
            assert stats["orphaned"] == 1
            transfer = db.get(FileTransfer, transfer_id)
            assert transfer.state == "expired"
            assert transfer.quota_released is True
            quota = db.scalars(select(FileTransferQuotaUsage)).all()
            assert all(item.reserved_bytes == 0 and item.active_count == 0 for item in quota)

        assert not (spool / transfer_id).exists()
        assert not (spool / "unreferenced").exists()


def test_storage_loss_releases_quota_without_reviving_content(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "file_transfer_dir", str(tmp_path / "missing-spool"))
    with api_client(tmp_path, monkeypatch) as (client, session_factory):
        _admin, alice, _bob, _agent_id, _credential, session, _target = _file_lab(client)
        reserved = client.post(
            f"/api/v1/sessions/{session['id']}/files/upload",
            json={
                "path": "/lost.bin",
                "size_bytes": 1,
                "sha256": hashlib.sha256(b"x").hexdigest(),
            },
            headers=auth(alice),
        )
        transfer_id = reserved.json()["transfer_id"]
        (tmp_path / "missing-spool" / transfer_id).rmdir()
        with session_factory() as db:
            stats = FileTransferService(db).reconcile()
            assert stats["released"] == 1
            transfer = db.get(FileTransfer, transfer_id)
            assert transfer.state == "expired"
            assert transfer.quota_released is True


def test_another_worker_can_finalize_a_stale_partial_upload(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "file_transfer_dir", str(tmp_path / "worker-spool"))
    monkeypatch.setattr(settings, "file_transfer_io_timeout_seconds", 1)
    with api_client(tmp_path, monkeypatch) as (client, session_factory):
        _admin, alice, _bob, _agent_id, _credential, session, _target = _file_lab(client)
        payload = b"complete"
        reserved = client.post(
            f"/api/v1/sessions/{session['id']}/files/upload",
            json={
                "path": "/worker.bin",
                "size_bytes": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
            },
            headers=auth(alice),
        )
        transfer_id = reserved.json()["transfer_id"]
        part = tmp_path / "worker-spool" / transfer_id / "incoming.part"
        part.write_bytes(b"old")
        old = datetime.now().timestamp() - 5
        os.utime(part, (old, old))
        with session_factory() as db:
            transfer = db.get(FileTransfer, transfer_id)
            transfer.state = "receiving"
            transfer.updated_at = datetime.now(UTC) - timedelta(seconds=5)
            db.commit()
        finalized = client.put(
            f"/api/v1/sessions/{session['id']}/files/transfers/{transfer_id}/upload-content",
            content=payload,
            headers={**auth(alice), "Content-Type": "application/octet-stream"},
        )
        assert finalized.status_code == 202, finalized.text
        with session_factory() as db:
            transfer = db.get(FileTransfer, transfer_id)
            assert transfer.state == "staged"
            assert transfer.operation_id is not None
            ready = tmp_path / "worker-spool" / transfer_id / "incoming.ready"
            assert ready.read_bytes() == payload


def test_session_close_and_agent_loss_cancel_active_transfers(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "file_transfer_dir", str(tmp_path / "cleanup-spool"))
    with api_client(tmp_path, monkeypatch) as (client, session_factory):
        from app.models.agent import Agent
        from app.repositories.agent_repository import AgentRepository
        from app.services.agent_service import AgentService

        _admin, alice, _bob, agent_id, _credential, session, _target = _file_lab(client)
        digest = hashlib.sha256(b"x").hexdigest()
        first = client.post(
            f"/api/v1/sessions/{session['id']}/files/upload",
            json={"path": "/one.bin", "size_bytes": 1, "sha256": digest},
            headers=auth(alice),
        )
        assert first.status_code == 202
        closed = client.post(
            f"/api/v1/sessions/{session['id']}/close", headers=auth(alice)
        )
        assert closed.status_code == 200, closed.text
        with session_factory() as db:
            transfer = db.get(FileTransfer, first.json()["transfer_id"])
            assert transfer.state == "cancelled"
            assert transfer.quota_released is True

        # A new session remains independently bound, but Agent loss cancels its transfer.
        reopened = client.post(
            "/api/v1/sessions",
            json={"reservation_id": session["reservation_id"], "capability_type": "sftp"},
            headers=auth(alice),
        )
        assert reopened.status_code == 201
        active = client.post(
            f"/api/v1/sessions/{reopened.json()['id']}/files/upload",
            json={"path": "/two.bin", "size_bytes": 1, "sha256": digest},
            headers=auth(alice),
        )
        assert active.status_code == 202
        with session_factory() as db:
            agent = db.get(Agent, agent_id)
            agent.last_seen_at = datetime.now(UTC) - timedelta(minutes=5)
            db.commit()
            AgentService(AgentRepository(db)).mark_stale_offline()
            transfer = db.get(FileTransfer, active.json()["transfer_id"])
            assert transfer.state == "cancelled"
            assert transfer.quota_released is True


def test_terminal_tombstone_prevents_late_stream_publish(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "file_transfer_dir", str(tmp_path / "tombstone-spool"))
    with api_client(tmp_path, monkeypatch) as (client, session_factory):
        _admin, alice, _bob, _agent_id, _credential, session, _target = _file_lab(client)
        digest = hashlib.sha256(b"x").hexdigest()
        reserved = client.post(
            f"/api/v1/sessions/{session['id']}/files/upload",
            json={"path": "/late.bin", "size_bytes": 1, "sha256": digest},
            headers=auth(alice),
        )
        assert reserved.status_code == 202
        transfer_id = reserved.json()["transfer_id"]

        from app.repositories.file_transfer_repository import FileTransferRepository

        with session_factory() as db:
            transfer = db.get(FileTransfer, transfer_id)
            repository = FileTransferRepository(db)
            claim_id = repository.claim_stream_write(
                transfer,
                datetime.now(UTC),
                datetime.now(UTC) - timedelta(minutes=1),
            )
            assert claim_id is not None
            terminated = repository.terminate(
                transfer_id, "cancelled", datetime.now(UTC)
            )
            assert terminated is not None
            assert not repository.publish_stream(
                transfer_id,
                claim_id,
                "staged",
                now=datetime.now(UTC),
                actual_bytes=1,
                sha256=digest,
            )
            tombstone = db.get(FileTransfer, transfer_id)
            assert tombstone.state == "cancelled"
            assert tombstone.quota_released is True
            assert tombstone.stream_claim_id is None
