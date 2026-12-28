"""add centralized Agent configuration

Revision ID: 20261225_01
Revises: 20261214_01
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261225_01"
down_revision: str | Sequence[str] | None = "20261214_01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("agents") as batch_op:
        batch_op.add_column(
            sa.Column(
                "profile_catalog",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'[]'"),
            )
        )

    op.create_table(
        "agent_config_versions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("agent_id", sa.String(length=36), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("desired_config", sa.JSON(), nullable=False),
        sa.Column("config_sha256", sa.String(length=64), nullable=False),
        sa.Column("created_by", sa.String(length=100), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(["agent_id"], ["agents.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "agent_id", "version", name="uq_agent_config_versions_agent_version"
        ),
    )
    op.create_index(
        "ix_agent_config_versions_latest",
        "agent_config_versions",
        ["agent_id", "version"],
        unique=False,
    )

    op.create_table(
        "agent_config_applies",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("agent_id", sa.String(length=36), nullable=False),
        sa.Column("config_version_id", sa.String(length=36), nullable=False),
        sa.Column("reported_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("message", sa.String(length=512), nullable=False, server_default=""),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reported_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'applied', 'failed', 'rolled_back')",
            name="ck_agent_config_applies_status",
        ),
        sa.ForeignKeyConstraint(["agent_id"], ["agents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["config_version_id"], ["agent_config_versions.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("config_version_id"),
    )
    op.create_index(
        "ix_agent_config_applies_agent_id",
        "agent_config_applies",
        ["agent_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_agent_config_applies_agent_id", table_name="agent_config_applies")
    op.drop_table("agent_config_applies")
    op.drop_index("ix_agent_config_versions_latest", table_name="agent_config_versions")
    op.drop_table("agent_config_versions")
    with op.batch_alter_table("agents") as batch_op:
        batch_op.drop_column("profile_catalog")
