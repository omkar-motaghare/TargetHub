import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.models.base import Base
from app.models.types import UTCDateTime

FILE_TRANSFER_STATES = (
    "reserved",
    "receiving",
    "staged",
    "ready",
    "claimed",
    "completed",
    "failed",
    "expired",
    "cancelled",
)


class FileTransfer(Base):
    __tablename__ = "file_transfers"
    __table_args__ = (
        CheckConstraint("direction IN ('upload', 'download')", name="ck_file_transfer_direction"),
        CheckConstraint(
            f"state IN ({', '.join(repr(value) for value in FILE_TRANSFER_STATES)})",
            name="ck_file_transfer_state",
        ),
        Index("ix_file_transfers_session_id_state", "session_id", "state"),
        Index("ix_file_transfers_session_id_id", "session_id", "id"),
        Index("ix_file_transfers_user_id_state", "user_id", "state"),
        Index("ix_file_transfers_agent_id_state", "agent_id", "state"),
        Index("ix_file_transfers_expires_at_state", "expires_at", "state"),
        UniqueConstraint("active_session_id", name="uq_file_transfer_active_session"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    operation_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("agent_operations.id", ondelete="SET NULL"),
        nullable=True,
        unique=True,
    )
    session_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("target_sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[str] = mapped_column(String(100), nullable=False)
    agent_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agents.id", ondelete="CASCADE"), nullable=False
    )
    resource_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_resources.id", ondelete="CASCADE"), nullable=False
    )
    direction: Mapped[str] = mapped_column(String(16), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="reserved")
    active_session_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("target_sessions.id", ondelete="CASCADE")
    )
    stream_claim_id: Mapped[str | None] = mapped_column(String(36))
    spool_relative_path: Mapped[str] = mapped_column(String(255), nullable=False)
    remote_path: Mapped[str] = mapped_column(String(4096), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    protocol: Mapped[str] = mapped_column(String(16), nullable=False)
    reserved_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    actual_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sha256: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    ready_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    content_claimed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    quota_released: Mapped[bool] = mapped_column(
        default=False, server_default=false(), nullable=False
    )


class FileTransferQuotaUsage(Base):
    __tablename__ = "file_transfer_quota_usage"
    __table_args__ = (
        CheckConstraint(
            "scope_kind IN ('global', 'user', 'agent')",
            name="ck_file_transfer_quota_scope",
        ),
        CheckConstraint("reserved_bytes >= 0", name="ck_file_transfer_quota_bytes"),
        CheckConstraint("active_count >= 0", name="ck_file_transfer_quota_count"),
        Index("ix_file_transfer_quota_scope", "scope_kind", "scope_id", unique=True),
    )

    scope_kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    scope_id: Mapped[str] = mapped_column(String(100), primary_key=True, default="")
    reserved_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    active_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )
