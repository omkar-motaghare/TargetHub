from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import and_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.models.file_transfer import FileTransfer, FileTransferQuotaUsage

TERMINAL_TRANSFER_STATES = {"completed", "failed", "expired", "cancelled"}


class FileTransferRepository:
    def __init__(self, db: Session):
        self.db = db

    def get(self, transfer_id: str) -> FileTransfer | None:
        return self.db.scalar(
            select(FileTransfer)
            .where(FileTransfer.id == transfer_id)
            .execution_options(populate_existing=True)
        )

    def get_owned(
        self, transfer_id: str, session_id: str, user_id: str
    ) -> FileTransfer | None:
        return self.db.scalar(
            select(FileTransfer)
            .where(
                FileTransfer.id == transfer_id,
                FileTransfer.session_id == session_id,
                FileTransfer.user_id == user_id,
            )
            .execution_options(populate_existing=True)
        )

    def by_operation_id(self, operation_id: str) -> FileTransfer | None:
        return self.db.scalar(
            select(FileTransfer)
            .where(FileTransfer.operation_id == operation_id)
            .execution_options(populate_existing=True)
        )

    def _quota(self, scope_kind: str, scope_id: str) -> FileTransferQuotaUsage:
        values = {
            "scope_kind": scope_kind,
            "scope_id": scope_id,
            "reserved_bytes": 0,
            "active_count": 0,
        }
        if self.db.bind.dialect.name == "postgresql":
            from sqlalchemy.dialects.postgresql import insert

            statement = insert(FileTransferQuotaUsage).values(**values).on_conflict_do_nothing(
                index_elements=["scope_kind", "scope_id"]
            )
        else:
            from sqlalchemy.dialects.sqlite import insert

            statement = insert(FileTransferQuotaUsage).values(**values).on_conflict_do_nothing(
                index_elements=["scope_kind", "scope_id"]
            )
        self.db.execute(statement)
        return self.db.scalar(
            select(FileTransferQuotaUsage)
            .where(
                FileTransferQuotaUsage.scope_kind == scope_kind,
                FileTransferQuotaUsage.scope_id == scope_id,
            )
            .with_for_update()
        )

    @staticmethod
    def _limits(
        scope_kind: str,
        user_bytes: int,
        user_count: int,
        agent_bytes: int,
        agent_count: int,
        global_bytes: int,
        global_count: int,
    ) -> tuple[int, int]:
        if scope_kind == "global":
            return global_bytes, global_count
        if scope_kind == "user":
            return user_bytes, user_count
        return agent_bytes, agent_count

    def _reserve_quota(
        self,
        transfer: FileTransfer,
        *,
        bytes_to_add: int,
        activate: bool,
        now: datetime,
        global_bytes: int,
        global_count: int,
        user_bytes: int,
        user_count: int,
        agent_bytes: int,
        agent_count: int,
    ) -> None:
        increment = 1 if activate else 0
        for scope_kind, scope_id in (
            ("global", ""),
            ("user", transfer.user_id),
            ("agent", transfer.agent_id),
        ):
            row = self._quota(scope_kind, scope_id)
            max_bytes, max_count = self._limits(
                scope_kind,
                user_bytes,
                user_count,
                agent_bytes,
                agent_count,
                global_bytes,
                global_count,
            )
            result = self.db.execute(
                update(FileTransferQuotaUsage)
                .where(
                    FileTransferQuotaUsage.scope_kind == scope_kind,
                    FileTransferQuotaUsage.scope_id == scope_id,
                    FileTransferQuotaUsage.reserved_bytes + bytes_to_add <= max_bytes,
                    FileTransferQuotaUsage.active_count + increment <= max_count,
                )
                .values(
                    reserved_bytes=FileTransferQuotaUsage.reserved_bytes + bytes_to_add,
                    active_count=FileTransferQuotaUsage.active_count + increment,
                    updated_at=now,
                )
                .execution_options(synchronize_session=False)
            )
            if result.rowcount != 1:
                self.db.rollback()
                if bytes_to_add > 0 and (
                    row.reserved_bytes + bytes_to_add > max_bytes
                ):
                    raise OverflowError("file transfer spool byte quota exceeded")
                raise RuntimeError("file transfer active quota exceeded")
    def reserve(
        self,
        transfer: FileTransfer,
        *,
        bytes_to_add: int,
        activate: bool,
        now: datetime,
        global_bytes: int,
        global_count: int,
        user_bytes: int,
        user_count: int,
        agent_bytes: int,
        agent_count: int,
    ) -> None:
        try:
            self._reserve_quota(
                transfer,
                bytes_to_add=bytes_to_add,
                activate=activate,
                now=now,
                global_bytes=global_bytes,
                global_count=global_count,
                user_bytes=user_bytes,
                user_count=user_count,
                agent_bytes=agent_bytes,
                agent_count=agent_count,
            )
            transfer.active_session_id = transfer.session_id if activate else None
            self.db.add(transfer)
            self.db.commit()
            self.db.refresh(transfer)
        except IntegrityError as exc:
            self.db.rollback()
            raise RuntimeError("this session already has an active file transfer") from exc
        except (OverflowError, RuntimeError):
            self.db.rollback()
            raise

    def reserve_additional_bytes(
        self,
        transfer: FileTransfer,
        *,
        size_bytes: int,
        now: datetime,
        global_bytes: int,
        global_count: int,
        user_bytes: int,
        user_count: int,
        agent_bytes: int,
        agent_count: int,
    ) -> bool:
        expected = transfer.reserved_bytes
        if expected:
            return expected == size_bytes
        bytes_to_add = size_bytes
        try:
            self._reserve_quota(
                transfer,
                bytes_to_add=bytes_to_add,
                activate=False,
                now=now,
                global_bytes=global_bytes,
                global_count=global_count,
                user_bytes=user_bytes,
                user_count=user_count,
                agent_bytes=agent_bytes,
                agent_count=agent_count,
            )
            claimed = self.db.execute(
                update(FileTransfer)
                .where(
                    FileTransfer.id == transfer.id,
                    FileTransfer.state == "reserved",
                    FileTransfer.reserved_bytes == 0,
                    FileTransfer.quota_released.is_(False),
                    FileTransfer.expires_at > now,
                )
                .values(reserved_bytes=size_bytes, updated_at=now)
                .execution_options(synchronize_session=False)
            ).rowcount
            if claimed != 1:
                self.db.rollback()
                current = self.get(transfer.id)
                return bool(
                    current
                    and current.state == "reserved"
                    and current.reserved_bytes == size_bytes
                )
            self.db.commit()
            transfer.reserved_bytes = size_bytes
            transfer.updated_at = now
            return True
        except (IntegrityError, OverflowError, RuntimeError):
            self.db.rollback()
            raise

    def link_operation(self, transfer: FileTransfer, operation_id: str) -> bool:
        now = datetime.now(transfer.expires_at.tzinfo)
        result = self.db.execute(
            update(FileTransfer)
            .where(
                FileTransfer.id == transfer.id,
                FileTransfer.state.in_(("reserved", "staged")),
                FileTransfer.operation_id.is_(None),
                FileTransfer.quota_released.is_(False),
            )
            .values(operation_id=operation_id, updated_at=now)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            self.db.rollback()
            current = self.get(transfer.id)
            if current is not None:
                transfer.state = current.state
                transfer.operation_id = current.operation_id
            return False
        self.db.commit()
        set_committed_value(transfer, "operation_id", operation_id)
        set_committed_value(transfer, "updated_at", now)
        return True

    def claim_content(
        self,
        transfer_id: str,
        session_id: str,
        user_id: str,
        agent_id: str,
        now: datetime,
    ) -> bool:
        result = self.db.execute(
            update(FileTransfer)
            .where(
                FileTransfer.id == transfer_id,
                FileTransfer.session_id == session_id,
                FileTransfer.user_id == user_id,
                FileTransfer.agent_id == agent_id,
                FileTransfer.state == "ready",
                FileTransfer.content_claimed_at.is_(None),
                FileTransfer.quota_released.is_(False),
                FileTransfer.expires_at > now,
            )
            .values(state="claimed", content_claimed_at=now, updated_at=now)
            .execution_options(synchronize_session=False)
        )
        self.db.commit()
        return result.rowcount == 1

    def claim_stream_write(
        self, transfer: FileTransfer, now: datetime, stale_before: datetime
    ) -> str | None:
        claim_id = str(uuid.uuid4())
        if transfer.direction == "download":
            guard = and_(
                FileTransfer.state == "reserved",
                FileTransfer.reserved_bytes > 0,
            )
        elif transfer.state == "reserved":
            guard = FileTransfer.state == "reserved"
        else:
            guard = and_(
                FileTransfer.state == "receiving",
                FileTransfer.updated_at <= stale_before,
            )
        result = self.db.execute(
            update(FileTransfer)
            .where(
                FileTransfer.id == transfer.id,
                guard,
                FileTransfer.quota_released.is_(False),
                FileTransfer.expires_at > now,
            )
            .values(
                state="receiving",
                stream_claim_id=claim_id,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        self.db.commit()
        if result.rowcount != 1:
            return None
        set_committed_value(transfer, "state", "receiving")
        set_committed_value(transfer, "stream_claim_id", claim_id)
        set_committed_value(transfer, "updated_at", now)
        return claim_id

    def publish_stream(
        self,
        transfer_id: str,
        claim_id: str,
        state: str,
        *,
        now: datetime,
        actual_bytes: int,
        sha256: str | None,
    ) -> bool:
        result = self.db.execute(
            update(FileTransfer)
            .where(
                FileTransfer.id == transfer_id,
                FileTransfer.state == "receiving",
                FileTransfer.stream_claim_id == claim_id,
                FileTransfer.quota_released.is_(False),
                FileTransfer.expires_at > now,
            )
            .values(
                state=state,
                stream_claim_id=None,
                actual_bytes=actual_bytes,
                sha256=sha256,
                ready_at=now,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        self.db.commit()
        return result.rowcount == 1

    def terminate(
        self,
        transfer_id: str,
        state: str,
        now: datetime,
        *,
        expected_claim_id: str | None = None,
        expected_states: set[str] | None = None,
    ) -> FileTransfer | None:
        guard = and_(
            FileTransfer.id == transfer_id,
            FileTransfer.quota_released.is_(False),
            ~FileTransfer.state.in_(TERMINAL_TRANSFER_STATES),
        )
        if expected_claim_id is not None:
            guard = and_(guard, FileTransfer.stream_claim_id == expected_claim_id)
        if expected_states is not None:
            guard = and_(guard, FileTransfer.state.in_(expected_states))
        claimed = self.db.execute(
            update(FileTransfer)
            .where(guard)
            .values(
                state=state,
                active_session_id=None,
                stream_claim_id=None,
                quota_released=True,
                completed_at=now,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        ).rowcount
        if claimed != 1:
            self.db.commit()
            return self.get(transfer_id)
        transfer = self.get(transfer_id)
        if transfer is None:
            self.db.rollback()
            return None
        for scope_kind, scope_id in (
            ("global", ""),
            ("user", transfer.user_id),
            ("agent", transfer.agent_id),
        ):
            row = self._quota(scope_kind, scope_id)
            row.reserved_bytes = max(0, row.reserved_bytes - transfer.reserved_bytes)
            row.active_count = max(0, row.active_count - 1)
            row.updated_at = now
        self.db.commit()
        self.db.refresh(transfer)
        return transfer
