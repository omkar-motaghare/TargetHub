"""remove deploy capability and Agent resource

Revision ID: 20261231_01
Revises: 20261229_01
"""

import hashlib
import json
from collections.abc import Sequence
from datetime import UTC, datetime

from alembic import op
import sqlalchemy as sa

revision: str = "20261231_01"
down_revision: str | Sequence[str] | None = "20261229_01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _digest(config: dict) -> str:
    encoded = json.dumps(
        config, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def upgrade() -> None:
    bind = op.get_bind()
    operations = sa.table(
        "agent_operations",
        sa.column("resource_type", sa.String()),
    )
    sessions = sa.table(
        "target_sessions",
        sa.column("capability_type", sa.String()),
        sa.column("capability_id", sa.String()),
        sa.column("agent_id", sa.String()),
        sa.column("resource_id", sa.String()),
        sa.column("status", sa.String()),
        sa.column("ended_at", sa.DateTime(timezone=True)),
    )
    capabilities = sa.table(
        "target_capabilities",
        sa.column("capability_type", sa.String()),
    )
    resources = sa.table(
        "agent_resources",
        sa.column("resource_type", sa.String()),
    )

    bind.execute(operations.delete().where(operations.c.resource_type == "deploy"))
    bind.execute(
        sessions.update()
        .where(
            sessions.c.capability_type == "deploy",
            sessions.c.status == "active",
        )
        .values(status="closed", ended_at=datetime.now(UTC))
    )
    bind.execute(
        sessions.update()
        .where(sessions.c.capability_type == "deploy")
        .values(capability_id=None, agent_id=None, resource_id=None)
    )
    bind.execute(capabilities.delete().where(capabilities.c.capability_type == "deploy"))
    bind.execute(resources.delete().where(resources.c.resource_type == "deploy"))

    config_versions = sa.table(
        "agent_config_versions",
        sa.column("id", sa.String()),
        sa.column("desired_config", sa.JSON()),
        sa.column("config_sha256", sa.String()),
    )
    for row in bind.execute(sa.select(config_versions.c.id, config_versions.c.desired_config)):
        config = row.desired_config
        if not isinstance(config, dict):
            continue
        desired_resources = config.get("resources")
        if not isinstance(desired_resources, list):
            continue
        cleaned = [
            item
            for item in desired_resources
            if not isinstance(item, dict) or item.get("resource_type") != "deploy"
        ]
        if len(cleaned) == len(desired_resources):
            continue
        next_config = {**config, "resources": cleaned}
        bind.execute(
            config_versions.update()
            .where(config_versions.c.id == row.id)
            .values(desired_config=next_config, config_sha256=_digest(next_config))
        )

    agents = sa.table(
        "agents",
        sa.column("id", sa.String()),
        sa.column("profile_catalog", sa.JSON()),
    )
    for row in bind.execute(sa.select(agents.c.id, agents.c.profile_catalog)):
        profiles = row.profile_catalog
        if not isinstance(profiles, list):
            continue
        cleaned = [
            item
            for item in profiles
            if not isinstance(item, dict) or item.get("resource_type") != "deploy"
        ]
        if len(cleaned) != len(profiles):
            bind.execute(
                agents.update()
                .where(agents.c.id == row.id)
                .values(profile_catalog=cleaned)
            )

    op.drop_table("artifacts")


def downgrade() -> None:
    op.create_table(
        "artifacts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.String(length=500), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("content_type", sa.String(length=100), nullable=True),
        sa.Column("storage_path", sa.String(length=512), nullable=False),
        sa.Column("uploaded_by", sa.String(length=100), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_artifacts_sha256", "artifacts", ["sha256"])
    op.create_index("ix_artifacts_uploaded_by", "artifacts", ["uploaded_by"])
    op.create_index("ix_artifacts_created_at", "artifacts", ["created_at"])
