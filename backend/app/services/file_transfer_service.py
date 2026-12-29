from __future__ import annotations

import hashlib
import hmac
import os
import shutil
import stat
import time
import urllib.parse
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import BinaryIO
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import ConflictResource, ResourceNotFound
from app.models.agent import Agent, AgentResource
from app.models.agent_operation import AgentOperation
from app.models.file_transfer import FileTransfer, FileTransferQuotaUsage
from app.models.reservation import Reservation
from app.models.session import TargetSession
from app.repositories.agent_operation_repository import AgentOperationRepository
from app.repositories.agent_repository import AgentRepository
from app.repositories.file_transfer_repository import (
    TERMINAL_TRANSFER_STATES,
    FileTransferRepository,
)
from app.repositories.session_repository import SessionRepository
from app.services.file_transfer_auth_service import FileTransferAuthService
from app.services.operation_signals import agent_key, signals

SAFE_DIRECTORY_MODE = 0o700
SAFE_FILE_MODE = 0o600
PUBLIC_PENDING = {"reserved", "receiving", "staged"}
ORPHAN_GRACE_SECONDS = 60


class FileTransferError(ValueError):
    def __init__(self, status_code: int, message: str):
        self.status_code = status_code
        super().__init__(message)


def utcnow() -> datetime:
    return datetime.now(UTC)


class FileTransferService:
    def __init__(self, db: Session):
        self.db = db
        self.repository = FileTransferRepository(db)

    # ---------------------------------------------------------------- lifecycle

    def validate_session(
        self, session_id: str, user_id: str, *, require_agent_online: bool = True
    ) -> TargetSession:
        session = self.db.get(TargetSession, session_id)
        if session is None or session.user_id != user_id:
            raise ResourceNotFound("File session", session_id)
        if session.status != "active" or self._as_utc(session.expires_at) <= utcnow():
            raise ResourceNotFound("File session", session_id)
        if session.capability_type not in {"ftp", "sftp"}:
            raise ConflictResource("Session is not an FTP or SFTP file session")
        reservation = self.db.get(Reservation, session.reservation_id)
        if (
            reservation is None
            or reservation.status != "active"
            or reservation.user_id != user_id
            or self._as_utc(reservation.ends_at) <= utcnow()
        ):
            raise ResourceNotFound("File session", session_id)
        if not session.agent_id or not session.resource_id:
            raise ResourceNotFound("File session", session_id)
        agent = self.db.get(Agent, session.agent_id)
        resource = self.db.get(AgentResource, session.resource_id)
        if (
            agent is None
            or resource is None
            or resource.agent_id != agent.id
            or resource.resource_type != session.capability_type
            or not resource.available
            or not agent.enabled
        ):
            raise ResourceNotFound("File session", session_id)
        if require_agent_online and agent.status != "online":
            raise ConflictResource("Configured Agent is offline")
        return session

    async def open(self, session_id: str, user_id: str, auth: dict[str, str]) -> dict:
        from app.services.agent_operation_service import AgentOperationService

        session = self.validate_session(session_id, user_id)
        envelope = FileTransferAuthService.seal(
            agent_id=str(session.agent_id),
            session_id=session.id,
            resource_id=str(session.resource_id),
            protocol=session.capability_type,
            auth=auth,
        )
        result = await AgentOperationService(
            AgentOperationRepository(self.db),
            SessionRepository(self.db),
            AgentRepository(self.db),
        ).execute_for_session_async(
            session=session,
            user_id=user_id,
            operation="open",
            params={"transport": "file", "auth": envelope},
        )
        return {
            "session_id": session.id,
            "protocol": session.capability_type,
            "connected": True,
            "root": "/",
            **({"message": result.get("message")} if result.get("message") else {}),
        }

    async def list(
        self, session_id: str, user_id: str, path: str
    ) -> dict:
        from app.services.agent_operation_service import AgentOperationService

        session = self.validate_session(session_id, user_id)
        result = await AgentOperationService(
            AgentOperationRepository(self.db),
            SessionRepository(self.db),
            AgentRepository(self.db),
        ).execute_for_session_async(
            session=session,
            user_id=user_id,
            operation="list",
            params={"path": path},
        )
        data = result.get("data") or {}
        entries = data.get("entries")
        if not isinstance(entries, list) or len(entries) > settings.file_transfer_max_entries:
            raise ConflictResource("Agent returned an invalid file listing")
        return {
            "session_id": session.id,
            "path": path,
            "entries": entries,
            "truncated": bool(data.get("truncated", False)),
        }

    async def close(self, session_id: str, user_id: str) -> dict:
        from app.services.agent_operation_service import AgentOperationService

        session = self.validate_session(session_id, user_id, require_agent_online=False)
        self.terminate_session_transfers(session_id, "cancelled")
        if self.db.get(Agent, session.agent_id).status == "online":
            await AgentOperationService(
                AgentOperationRepository(self.db),
                SessionRepository(self.db),
                AgentRepository(self.db),
            ).execute_for_session_async(
                session=session,
                user_id=user_id,
                operation="close",
                params={},
            )
        return {"connected": False}

    # --------------------------------------------------------------- reservations

    def reserve_upload(
        self, session_id: str, user_id: str, path: str, size_bytes: int, checksum: str
    ) -> FileTransfer:
        session = self.validate_session(session_id, user_id)
        self._check_file_size(size_bytes)
        transfer = self._new_transfer(
            session=session,
            user_id=user_id,
            direction="upload",
            path=path,
            reserved_bytes=size_bytes,
            checksum=checksum.lower(),
        )
        self._create_transfer_directory(transfer)
        try:
            self._reserve(transfer, bytes_to_add=size_bytes, activate=True)
        except Exception:
            self._remove_transfer_directory(transfer)
            self.db.rollback()
            raise
        return transfer

    def reserve_download(
        self, session_id: str, user_id: str, path: str
    ) -> FileTransfer:
        from app.services.agent_operation_service import AgentOperationService

        session = self.validate_session(session_id, user_id)
        transfer = self._new_transfer(
            session=session,
            user_id=user_id,
            direction="download",
            path=path,
            reserved_bytes=0,
            checksum=None,
        )
        self._create_transfer_directory(transfer)
        try:
            self._reserve(transfer, bytes_to_add=0, activate=True)
            operation_id = str(uuid.uuid4())
            sink_url = self.signed_agent_url(transfer, operation_id, "sink")
            operation = AgentOperationService(
                AgentOperationRepository(self.db),
                SessionRepository(self.db),
                AgentRepository(self.db),
            ).submit_for_session(
                session=session,
                user_id=user_id,
                operation="download",
                params={"path": path, "sink_url": sink_url},
                operation_id=operation_id,
                detached=True,
                notify=False,
                commit=False,
            )
            if not self.repository.link_operation(transfer, operation.id):
                raise FileTransferError(409, "Download reservation is no longer active")
            signals.notify(agent_key(session.agent_id))
        except Exception:
            if transfer.operation_id:
                transfer.state = "failed"
                transfer.completed_at = utcnow()
                self.terminate_transfer(transfer, "failed")
            else:
                self.db.rollback()
                self.terminate_transfer(transfer, "failed")
            self._remove_transfer_directory(transfer)
            raise
        return transfer

    async def store_upload(
        self,
        session_id: str,
        user_id: str,
        transfer_id: str,
        stream: AsyncIterator[bytes],
        declared_length: int,
    ) -> FileTransfer:
        from app.services.agent_operation_service import AgentOperationService

        session = self.validate_session(session_id, user_id)
        transfer = self._owned_transfer(transfer_id, session_id, user_id)
        transfer_directory = self._transfer_path(transfer)
        destination = transfer_directory / "incoming.part"
        if (
            transfer.direction != "upload"
            or transfer.state not in {"reserved", "receiving"}
            or transfer.expires_at <= utcnow()
            or (
                transfer.state == "receiving"
                and destination.exists()
                and destination.stat().st_mtime
                > time.time() - settings.file_transfer_io_timeout_seconds
            )
        ):
            raise FileTransferError(409, "Upload reservation is not writable")
        if declared_length != transfer.reserved_bytes:
            raise FileTransferError(409, "Content-Length does not match the reservation")
        claim_time = utcnow()
        claim_id = self.repository.claim_stream_write(
            transfer,
            claim_time,
            claim_time
            - timedelta(seconds=settings.file_transfer_io_timeout_seconds),
        )
        if claim_id is None:
            raise FileTransferError(409, "Upload reservation was already claimed")
        destination = transfer_directory / f"incoming.{claim_id}.part"
        digest = hashlib.sha256()
        actual = 0
        try:
            descriptor = os.open(
                destination,
                os.O_WRONLY
                | os.O_CREAT
                | os.O_TRUNC
                | getattr(os, "O_NOFOLLOW", 0),
                SAFE_FILE_MODE,
            )
            with os.fdopen(descriptor, "wb") as output:
                async for chunk in stream:
                    if not chunk:
                        continue
                    actual += len(chunk)
                    if actual > transfer.reserved_bytes:
                        raise FileTransferError(413, "Upload exceeds its reservation")
                    digest.update(chunk)
                    await self._write_chunk(output, chunk)
                await self._flush_file(output)
        except BaseException:
            self._unlink(destination)
            self.terminate_transfer(
                transfer, "failed", expected_claim_id=claim_id
            )
            raise
        if actual != declared_length or digest.hexdigest() != transfer.sha256:
            self._unlink(destination)
            self.terminate_transfer(
                transfer, "failed", expected_claim_id=claim_id
            )
            raise FileTransferError(422, "Upload length or checksum does not match")
        ready = destination.with_name("incoming.ready")
        os.replace(destination, ready)
        self._fsync_dir(ready.parent)
        if not self.repository.publish_stream(
            transfer.id,
            claim_id,
            "staged",
            now=utcnow(),
            actual_bytes=actual,
            sha256=transfer.sha256,
        ):
            self._unlink(ready)
            raise FileTransferError(409, "Upload stream could not be published")
        self.db.refresh(transfer)
        try:
            operation_id = str(uuid.uuid4())
            source_url = self.signed_agent_url(transfer, operation_id, "source")
            operation = AgentOperationService(
                AgentOperationRepository(self.db),
                SessionRepository(self.db),
                AgentRepository(self.db),
            ).submit_for_session(
                session=session,
                user_id=user_id,
                operation="upload",
                params={
                    "path": transfer.remote_path,
                    "source_url": source_url,
                    "size_bytes": actual,
                    "sha256": transfer.sha256,
                },
                operation_id=operation_id,
                detached=True,
                notify=False,
                commit=False,
            )
            if not self.repository.link_operation(transfer, operation.id):
                operation_repository = AgentOperationRepository(self.db)
                operation.status = "cancelled"
                operation.completed_at = utcnow()
                operation_repository.save(operation)
                raise FileTransferError(409, "Upload operation could not be linked")
            signals.notify(agent_key(session.agent_id))
        except Exception:
            self.terminate_transfer(
                transfer,
                "failed",
                expected_states={"staged"},
            )
            raise
        return transfer

    async def store_agent_download(
        self,
        transfer: FileTransfer,
        stream: AsyncIterator[bytes],
        declared_length: int,
    ) -> FileTransfer:
        transfer_directory = self._transfer_path(transfer)
        if transfer.direction != "download" or transfer.state != "reserved":
            raise FileTransferError(409, "Download sink is not writable")
        if transfer.reserved_bytes != declared_length:
            raise FileTransferError(409, "Download content length changed")
        claim_time = utcnow()
        claim_id = self.repository.claim_stream_write(
            transfer,
            claim_time,
            claim_time - timedelta(seconds=settings.file_transfer_io_timeout_seconds),
        )
        if claim_id is None:
            raise FileTransferError(409, "Download sink was already claimed")
        destination = transfer_directory / f"outgoing.{claim_id}.part"
        digest = hashlib.sha256()
        actual = 0
        try:
            descriptor = os.open(
                destination,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                SAFE_FILE_MODE,
            )
            with os.fdopen(descriptor, "wb") as output:
                async for chunk in stream:
                    if not chunk:
                        continue
                    actual += len(chunk)
                    if actual > transfer.reserved_bytes:
                        raise FileTransferError(413, "Download exceeds its reservation")
                    digest.update(chunk)
                    await self._write_chunk(output, chunk)
                await self._flush_file(output)
        except BaseException:
            self._unlink(destination)
            self.terminate_transfer(
                transfer, "failed", expected_claim_id=claim_id
            )
            raise
        if actual != declared_length:
            self._unlink(destination)
            self.terminate_transfer(
                transfer, "failed", expected_claim_id=claim_id
            )
            raise FileTransferError(422, "Download length does not match remote size")
        ready = destination.with_name("outgoing.ready")
        os.replace(destination, ready)
        self._fsync_dir(ready.parent)
        if not self.repository.publish_stream(
            transfer.id,
            claim_id,
            "ready",
            now=utcnow(),
            actual_bytes=actual,
            sha256=digest.hexdigest(),
        ):
            self._unlink(ready)
            raise FileTransferError(409, "Download reservation is no longer active")
        self.db.refresh(transfer)
        return transfer

    def reserve_agent_download(self, transfer: FileTransfer, size_bytes: int) -> None:
        self._check_file_size(size_bytes)
        self.db.refresh(transfer)
        if transfer.state != "reserved":
            raise FileTransferError(409, "Download reservation is not pending")
        if transfer.reserved_bytes == size_bytes and size_bytes > 0:
            return
        try:
            if not self.repository.reserve_additional_bytes(
                transfer,
                size_bytes=size_bytes,
                now=utcnow(),
                global_bytes=settings.file_transfer_global_max_bytes,
                global_count=settings.file_transfer_global_max_active,
                user_bytes=settings.file_transfer_user_max_bytes,
                user_count=settings.file_transfer_user_max_active,
                agent_bytes=settings.file_transfer_agent_max_bytes,
                agent_count=settings.file_transfer_agent_max_active,
            ):
                raise FileTransferError(409, "Download is already reserved")
        except OverflowError as exc:
            self.db.rollback()
            raise FileTransferError(
                507, "File transfer spool byte quota exceeded"
            ) from exc
        except RuntimeError as exc:
            self.db.rollback()
            raise FileTransferError(429, str(exc)) from exc

    # ----------------------------------------------------------------- browser

    def status(self, session_id: str, user_id: str, transfer_id: str) -> FileTransfer:
        self.validate_session(session_id, user_id, require_agent_online=False)
        return self._owned_transfer(transfer_id, session_id, user_id)

    def claim_content(self, session_id: str, user_id: str, transfer_id: str) -> tuple[FileTransfer, Path]:
        session = self.validate_session(session_id, user_id, require_agent_online=False)
        transfer = self._owned_transfer(transfer_id, session_id, user_id)
        if not self.repository.claim_content(
            transfer_id,
            session_id,
            user_id,
            str(session.agent_id),
            utcnow(),
        ):
            raise FileTransferError(409, "Download has already been claimed or is not ready")
        self.db.refresh(transfer)
        path = self._transfer_path(transfer) / "outgoing.ready"
        try:
            self._require_regular_file(path)
        except Exception:
            self.terminate_transfer(
                transfer, "failed", expected_states={"claimed"}
            )
            raise
        return transfer, path

    def content_stream(self, transfer: FileTransfer, path: Path) -> Iterator[bytes]:
        try:
            with path.open("rb") as stream:
                while chunk := stream.read(settings.file_transfer_chunk_bytes):
                    yield chunk
        except BaseException:
            self.terminate_transfer(
                transfer, "failed", expected_states={"claimed"}
            )
            raise
        else:
            self.terminate_transfer(
                transfer, "completed", expected_states={"claimed"}
            )

    def get_agent_source(self, transfer: FileTransfer) -> Path:
        path = self._transfer_path(transfer) / "incoming.ready"
        if transfer.direction != "upload" or transfer.state not in {"staged", "receiving"}:
            raise FileTransferError(409, "Upload source is not available")
        self._require_regular_file(path)
        return path

    # ------------------------------------------------------------------- callbacks

    def signed_agent_url(self, transfer: FileTransfer, operation_id: str, direction: str) -> str:
        expires = int(time.time()) + max(
            30, settings.file_transfer_callback_ttl_seconds
        )
        signature = self._agent_signature(
            transfer.id,
            operation_id,
            transfer.agent_id,
            direction,
            expires,
        )
        endpoint = "source" if direction == "source" else "sink"
        parsed = urllib.parse.urlsplit(settings.targethub_public_url)
        if parsed.scheme != "https" or not parsed.netloc:
            raise ConflictResource(
                "Authenticated file transfer callbacks require an HTTPS TARGETHUB_PUBLIC_URL"
            )
        base = settings.targethub_public_url.rstrip("/")
        return (
            f"{base}/api/v1/agent-file-transfers/{quote(transfer.id)}/{endpoint}"
            f"?operation_id={quote(operation_id)}&agent_id={quote(transfer.agent_id)}"
            f"&expires={expires}&signature={signature}"
        )

    def verify_agent_callback(
        self,
        transfer_id: str,
        operation_id: str,
        agent_id: str,
        direction: str,
        expires: int,
        signature: str,
    ) -> FileTransfer:
        if expires < int(time.time()):
            raise FileTransferError(403, "Transfer link has expired")
        expected = self._agent_signature(
            transfer_id, operation_id, agent_id, direction, expires
        )
        if not hmac.compare_digest(expected, signature):
            raise FileTransferError(403, "Invalid transfer link")
        transfer = self.repository.get(transfer_id)
        if (
            transfer is None
            or transfer.operation_id != operation_id
            or transfer.agent_id != agent_id
            or transfer.state in TERMINAL_TRANSFER_STATES
            or transfer.expires_at <= utcnow()
        ):
            raise FileTransferError(404, "Transfer not found")
        operation = AgentOperationRepository(self.db).get(operation_id)
        if (
            operation is None
            or operation.status not in {"pending", "in_progress"}
            or operation.agent_id != agent_id
            or operation.session_id != transfer.session_id
            or operation.resource_id != transfer.resource_id
        ):
            raise FileTransferError(409, "Transfer operation is no longer claimable")
        return transfer

    @staticmethod
    def _agent_signature(
        transfer_id: str,
        operation_id: str,
        agent_id: str,
        direction: str,
        expires: int,
    ) -> str:
        message = b"\0".join(
            (
                b"targethub-agent-file-transfer",
                transfer_id.encode(),
                operation_id.encode(),
                agent_id.encode(),
                direction.encode(),
                str(expires).encode(),
            )
        )
        return hmac.new(settings.secret_key.encode(), message, hashlib.sha256).hexdigest()

    # --------------------------------------------------------------- completion

    def for_operation(self, operation_id: str) -> FileTransfer | None:
        return self.repository.by_operation_id(operation_id)

    def operation_completed(
        self, transfer: FileTransfer, *, success: bool, data: dict
    ) -> None:
        if transfer.state in TERMINAL_TRANSFER_STATES or transfer.quota_released:
            return
        if transfer.direction == "download" and transfer.state == "claimed":
            return
        if not success:
            self.terminate_transfer(transfer, "failed")
            return
        try:
            reported_bytes = int(data.get("bytes", -1))
        except (TypeError, ValueError):
            reported_bytes = -1
        metadata_matches = (
            reported_bytes == transfer.actual_bytes
            and str(data.get("sha256", "")).lower()
            == (transfer.sha256 or "").lower()
        )
        if transfer.direction == "upload":
            if not metadata_matches:
                self.terminate_transfer(transfer, "failed")
                return
            self.terminate_transfer(transfer, "completed")
            return
        if transfer.state != "ready" or not metadata_matches:
            self.terminate_transfer(transfer, "failed")

    def terminate_transfer(
        self,
        transfer: FileTransfer,
        state: str,
        *,
        expected_claim_id: str | None = None,
        expected_states: set[str] | None = None,
    ) -> bool:
        terminal = self.repository.terminate(
            transfer.id,
            state,
            utcnow(),
            expected_claim_id=expected_claim_id,
            expected_states=expected_states,
        )
        if terminal is None:
            return False
        if terminal.quota_released and terminal.state == state:
            self._remove_transfer_directory(transfer)
            return True
        return False

    def terminate_session_transfers(self, session_id: str, state: str) -> int:
        transfers = list(
            self.db.scalars(
                select(FileTransfer).where(
                    FileTransfer.session_id == session_id,
                    FileTransfer.quota_released.is_(False),
                )
            ).all()
        )
        for transfer in transfers:
            self.terminate_transfer(transfer, state)
        return len(transfers)

    def cleanup_agent_transfers(self, agent_id: str) -> int:
        transfers = list(
            self.db.scalars(
                select(FileTransfer).where(
                    FileTransfer.agent_id == agent_id,
                    FileTransfer.quota_released.is_(False),
                )
            ).all()
        )
        for transfer in transfers:
            self.terminate_transfer(transfer, "cancelled")
        return len(transfers)

    def reconcile(self, now: datetime | None = None) -> dict[str, int]:
        now = now or utcnow()
        stats = {"expired": 0, "orphaned": 0, "released": 0}
        rows = list(self.db.scalars(select(FileTransfer)).all())
        for transfer in rows:
            directory = self._transfer_path(transfer)
            operation = (
                self.db.get(AgentOperation, transfer.operation_id)
                if transfer.operation_id
                else None
            )
            if (
                transfer.quota_released
                or self._as_utc(transfer.expires_at) <= now
                or transfer.state in TERMINAL_TRANSFER_STATES
                or not directory.is_dir()
                or (
                    operation is not None
                    and operation.status in {"failed", "cancelled", "timed_out"}
                )
            ):
                if not transfer.quota_released:
                    if (
                        operation is not None
                        and operation.status in {"failed", "cancelled", "timed_out"}
                    ):
                        transfer.state = (
                            "cancelled" if operation.status == "cancelled" else "failed"
                        )
                        transfer.completed_at = now
                    elif transfer.state not in TERMINAL_TRANSFER_STATES:
                        transfer.state = "expired"
                    if self.terminate_transfer(transfer, transfer.state):
                        stats["released"] += 1
                elif directory.exists():
                    self._remove_transfer_directory(transfer)
                if transfer.state == "expired":
                    stats["expired"] += 1
        root = self.storage_root()
        referenced = {item.spool_relative_path for item in rows}
        for child in root.iterdir():
            if child.name not in referenced:
                if now.timestamp() - child.stat().st_mtime < ORPHAN_GRACE_SECONDS:
                    continue
                self._remove_path(child)
                stats["orphaned"] += 1
        self._reconcile_quota(now)
        return stats

    def _reconcile_quota(self, now: datetime) -> None:
        aggregates: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
        transfers = list(
            self.db.scalars(
                select(FileTransfer).where(FileTransfer.quota_released.is_(False))
            ).all()
        )
        for transfer in transfers:
            for key in (
                ("global", ""),
                ("user", transfer.user_id),
                ("agent", transfer.agent_id),
            ):
                aggregates[key][0] += transfer.reserved_bytes
                aggregates[key][1] += 1
        self.repository._quota("global", "")
        rows = list(self.db.scalars(select(FileTransferQuotaUsage)).all())
        for row in rows:
            reserved, active = aggregates.get((row.scope_kind, row.scope_id), [0, 0])
            row.reserved_bytes = reserved
            row.active_count = active
            row.updated_at = now
        for (scope_kind, scope_id), (reserved, active) in aggregates.items():
            if not any(
                row.scope_kind == scope_kind and row.scope_id == scope_id for row in rows
            ):
                self.db.add(
                    FileTransferQuotaUsage(
                        scope_kind=scope_kind,
                        scope_id=scope_id,
                        reserved_bytes=reserved,
                        active_count=active,
                        updated_at=now,
                    )
                )
        self.db.commit()

    # --------------------------------------------------------------------- files

    @staticmethod
    def storage_root() -> Path:
        configured = Path(settings.file_transfer_dir)
        if configured.is_symlink():
            raise RuntimeError("FILE_TRANSFER_DIR must not be a symlink")
        configured.mkdir(parents=True, exist_ok=True, mode=SAFE_DIRECTORY_MODE)
        root = configured.resolve()
        if not root.is_dir():
            raise RuntimeError("FILE_TRANSFER_DIR must be a directory")
        os.chmod(root, SAFE_DIRECTORY_MODE)
        return root

    def _transfer_path(self, transfer: FileTransfer) -> Path:
        relative = transfer.spool_relative_path
        if not relative or not relative.replace("-", "").isalnum() or "/" in relative:
            raise ResourceNotFound("Transfer storage", transfer.id)
        root = self.storage_root()
        candidate = (root / relative).resolve()
        if candidate.parent != root:
            raise ResourceNotFound("Transfer storage", transfer.id)
        if candidate.is_symlink():
            raise ResourceNotFound("Transfer storage", transfer.id)
        return candidate

    def _create_transfer_directory(self, transfer: FileTransfer) -> None:
        path = self.storage_root() / transfer.spool_relative_path
        path.mkdir(mode=SAFE_DIRECTORY_MODE)
        os.chmod(path, SAFE_DIRECTORY_MODE)

    def _remove_transfer_directory(self, transfer: FileTransfer) -> None:
        try:
            self._remove_path(self._transfer_path(transfer))
        except ResourceNotFound:
            return

    @staticmethod
    def _remove_path(path: Path) -> None:
        if not path.exists() and not path.is_symlink():
            return
        if path.is_symlink():
            path.unlink()
            return
        if path.is_dir():
            shutil.rmtree(path)
            return
        path.unlink()

    @staticmethod
    def _unlink(path: Path) -> None:
        path.unlink(missing_ok=True)

    @staticmethod
    def _require_regular_file(path: Path) -> None:
        if path.is_symlink() or not path.exists() or not stat.S_ISREG(path.stat().st_mode):
            raise ResourceNotFound("Transfer content", path.name)

    @staticmethod
    def _fsync_dir(path: Path) -> None:
        if not hasattr(os, "O_DIRECTORY"):
            return
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    @staticmethod
    async def _write_chunk(output: BinaryIO, chunk: bytes) -> None:
        offset = 0
        while offset < len(chunk):
            offset += output.write(chunk[offset:])

    @staticmethod
    async def _flush_file(output: BinaryIO) -> None:
        output.flush()
        os.fsync(output.fileno())

    # -------------------------------------------------------------------- helpers

    def _new_transfer(
        self,
        *,
        session: TargetSession,
        user_id: str,
        direction: str,
        path: str,
        reserved_bytes: int,
        checksum: str | None,
    ) -> FileTransfer:
        transfer_id = str(uuid.uuid4())
        name = path.rsplit("/", 1)[-1]
        if not name or name in {".", ".."} or len(name) > 255 or "\0" in name:
            raise FileTransferError(422, "File path must end with a valid name")
        return FileTransfer(
            id=transfer_id,
            session_id=session.id,
            user_id=user_id,
            agent_id=session.agent_id,
            resource_id=session.resource_id,
            direction=direction,
            state="reserved",
            spool_relative_path=transfer_id,
            remote_path=path,
            name=name,
            protocol=session.capability_type,
            active_session_id=session.id,
            reserved_bytes=reserved_bytes,
            actual_bytes=0,
            sha256=checksum,
            expires_at=min(
                utcnow() + timedelta(seconds=settings.file_transfer_ttl_seconds),
                self._as_utc(session.expires_at),
            ),
        )

    def _reserve(self, transfer: FileTransfer, *, bytes_to_add: int, activate: bool) -> None:
        try:
            self.repository.reserve(
                transfer,
                bytes_to_add=bytes_to_add,
                activate=activate,
                now=utcnow(),
                global_bytes=settings.file_transfer_global_max_bytes,
                global_count=settings.file_transfer_global_max_active,
                user_bytes=settings.file_transfer_user_max_bytes,
                user_count=settings.file_transfer_user_max_active,
                agent_bytes=settings.file_transfer_agent_max_bytes,
                agent_count=settings.file_transfer_agent_max_active,
            )
        except OverflowError as exc:
            raise FileTransferError(507, "File transfer spool byte quota exceeded") from exc
        except RuntimeError as exc:
            raise FileTransferError(429, str(exc)) from exc

    def _check_file_size(self, size_bytes: int) -> None:
        if size_bytes > settings.file_transfer_max_file_bytes:
            raise FileTransferError(413, "File exceeds the configured transfer limit")
        if size_bytes < 0:
            raise FileTransferError(422, "File size must not be negative")

    def _owned_transfer(
        self, transfer_id: str, session_id: str, user_id: str
    ) -> FileTransfer:
        transfer = self.repository.get_owned(transfer_id, session_id, user_id)
        if transfer is None:
            raise ResourceNotFound("File transfer", transfer_id)
        return transfer

    @staticmethod
    def response(transfer: FileTransfer) -> dict:
        status = "pending" if transfer.state in PUBLIC_PENDING else transfer.state
        return {
            "transfer_id": transfer.id,
            "direction": transfer.direction,
            "path": transfer.remote_path,
            "name": transfer.name,
            "size_bytes": transfer.actual_bytes or transfer.reserved_bytes or None,
            "sha256": transfer.sha256,
            "status": status,
            "created_at": transfer.created_at,
            "completed_at": transfer.completed_at,
        }

    @staticmethod
    def _as_utc(value: datetime) -> datetime:
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
