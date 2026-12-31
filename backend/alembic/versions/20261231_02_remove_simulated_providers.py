"""remove simulated provider capabilities and Agent resources

Revision ID: 20261231_02
Revises: 20261231_01
"""

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "20261231_02"
down_revision: str | Sequence[str] | None = "20261231_01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _is_simulated(value) -> bool:
    if not isinstance(value, dict):
        return False
    return value.get("driver") == "simulated" or value.get("mode") == "simulated"


def upgrade() -> None:
    bind = op.get_bind()
    capabilities = sa.table(
        "target_capabilities",
        sa.column("id", sa.String()),
        sa.column("provider_config", sa.JSON()),
    )
    resources = sa.table(
        "agent_resources",
        sa.column("id", sa.String()),
        sa.column("resource_key", sa.String()),
        sa.column("metadata", sa.JSON()),
    )
    sessions = sa.table(
        "target_sessions",
        sa.column("capability_id", sa.String()),
        sa.column("resource_id", sa.String()),
        sa.column("status", sa.String()),
        sa.column("ended_at", sa.DateTime(timezone=True)),
    )

    capability_ids = [
        row.id
        for row in bind.execute(sa.select(capabilities.c.id, capabilities.c.provider_config))
        if _is_simulated(row.provider_config)
    ]
    resource_ids = [
        row.id
        for row in bind.execute(
            sa.select(resources.c.id, resources.c.resource_key, resources.c.metadata)
        )
        if (
            str(row.resource_key).startswith("sim://")
            or isinstance(row.metadata, dict)
            and row.metadata.get("simulated") is True
        )
    ]

    if capability_ids:
        bind.execute(
            sessions.update()
            .where(
                sessions.c.capability_id.in_(capability_ids),
                sessions.c.status == "active",
            )
            .values(status="closed", ended_at=datetime.now(UTC))
        )
        bind.execute(
            sessions.update()
            .where(sessions.c.capability_id.in_(capability_ids))
            .values(capability_id=None)
        )
        bind.execute(
            capabilities.delete().where(capabilities.c.id.in_(capability_ids))
        )
    if resource_ids:
        bind.execute(
            sessions.update()
            .where(sessions.c.resource_id.in_(resource_ids), sessions.c.status == "active")
            .values(status="closed", ended_at=datetime.now(UTC))
        )
        bind.execute(
            sessions.update()
            .where(sessions.c.resource_id.in_(resource_ids))
            .values(resource_id=None)
        )
        bind.execute(resources.delete().where(resources.c.id.in_(resource_ids)))


def downgrade() -> None:
    pass
