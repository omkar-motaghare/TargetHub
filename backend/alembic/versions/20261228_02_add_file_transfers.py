"""add durable browser file transfers

Revision ID: 20261228_02
Revises: 20261228_01
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261228_02"
down_revision: str | Sequence[str] | None = "20261228_01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TRANSFER_STATES = (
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


def upgrade() -> None:
    op.create_table(
        "file_transfers",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("operation_id", sa.String(length=36), nullable=True),
        sa.Column("session_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=100), nullable=False),
        sa.Column("agent_id", sa.String(length=36), nullable=False),
        sa.Column("resource_id", sa.String(length=36), nullable=False),
        sa.Column("direction", sa.String(length=16), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("active_session_id", sa.String(length=36), nullable=True),
        sa.Column("stream_claim_id", sa.String(length=36), nullable=True),
        sa.Column("spool_relative_path", sa.String(length=255), nullable=False),
        sa.Column("remote_path", sa.String(length=4096), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("protocol", sa.String(length=16), nullable=False),
        sa.Column("reserved_bytes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("actual_bytes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sha256", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ready_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("content_claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("quota_released", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.CheckConstraint(
            "direction IN ('upload', 'download')", name="ck_file_transfer_direction"
        ),
        sa.CheckConstraint(
            "state IN (" + ", ".join(repr(value) for value in TRANSFER_STATES) + ")",
            name="ck_file_transfer_state",
        ),
        sa.ForeignKeyConstraint(
            ["operation_id"], ["agent_operations.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["session_id"], ["target_sessions.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["active_session_id"], ["target_sessions.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["agent_id"], ["agents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["resource_id"], ["agent_resources.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("operation_id"),
        sa.UniqueConstraint("active_session_id", name="uq_file_transfer_active_session"),
    )
    op.create_index(
        "ix_file_transfers_session_id_state", "file_transfers", ["session_id", "state"]
    )
    op.create_index("ix_file_transfers_session_id_id", "file_transfers", ["session_id", "id"])
    op.create_index(
        "ix_file_transfers_user_id_state", "file_transfers", ["user_id", "state"]
    )
    op.create_index(
        "ix_file_transfers_agent_id_state", "file_transfers", ["agent_id", "state"]
    )
    op.create_index(
        "ix_file_transfers_expires_at_state", "file_transfers", ["expires_at", "state"]
    )

    op.create_table(
        "file_transfer_quota_usage",
        sa.Column("scope_kind", sa.String(length=16), nullable=False),
        sa.Column("scope_id", sa.String(length=100), nullable=False),
        sa.Column("reserved_bytes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("active_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "scope_kind IN ('global', 'user', 'agent')",
            name="ck_file_transfer_quota_scope",
        ),
        sa.CheckConstraint(
            "reserved_bytes >= 0", name="ck_file_transfer_quota_bytes"
        ),
        sa.CheckConstraint("active_count >= 0", name="ck_file_transfer_quota_count"),
        sa.PrimaryKeyConstraint("scope_kind", "scope_id"),
    )
    op.create_index(
        "ix_file_transfer_quota_scope",
        "file_transfer_quota_usage",
        ["scope_kind", "scope_id"],
        unique=True,
    )
    op.execute(
        sa.text(
            "INSERT INTO file_transfer_quota_usage "
            "(scope_kind, scope_id, reserved_bytes, active_count) "
            "VALUES ('global', '', 0, 0)"
        )
    )


def downgrade() -> None:
    op.drop_index(
        "ix_file_transfer_quota_scope", table_name="file_transfer_quota_usage"
    )
    op.drop_table("file_transfer_quota_usage")
    op.drop_index("ix_file_transfers_expires_at_state", table_name="file_transfers")
    op.drop_index("ix_file_transfers_agent_id_state", table_name="file_transfers")
    op.drop_index("ix_file_transfers_user_id_state", table_name="file_transfers")
    op.drop_index("ix_file_transfers_session_id_id", table_name="file_transfers")
    op.drop_index("ix_file_transfers_session_id_state", table_name="file_transfers")
    op.drop_table("file_transfers")
