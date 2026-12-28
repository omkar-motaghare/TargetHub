import uuid
from datetime import datetime

from sqlalchemy import JSON, CheckConstraint, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from app.models.base import Base
from app.models.types import UTCDateTime


class AgentConfigVersion(Base):
    __tablename__ = "agent_config_versions"
    __table_args__ = (
        UniqueConstraint("agent_id", "version", name="uq_agent_config_versions_agent_version"),
        Index("ix_agent_config_versions_latest", "agent_id", "version"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    agent_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agents.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    desired_config: Mapped[dict] = mapped_column(JSON, nullable=False)
    config_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now()
    )

    agent = relationship("Agent", back_populates="config_versions")
    apply = relationship(
        "AgentConfigApply",
        back_populates="config_version",
        uselist=False,
        cascade="all, delete-orphan",
    )


class AgentConfigApply(Base):
    __tablename__ = "agent_config_applies"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'applied', 'failed', 'rolled_back')",
            name="ck_agent_config_applies_status",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    agent_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    config_version_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("agent_config_versions.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    reported_version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    message: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reported_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now()
    )

    agent = relationship("Agent", back_populates="config_applies")
    config_version = relationship("AgentConfigVersion", back_populates="apply")
