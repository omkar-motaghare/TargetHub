"""remove target-tag workflows

Revision ID: 20261214_01
Revises: 20261130_01
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261214_01"
down_revision: str | Sequence[str] | None = "20261130_01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    targets = sa.table("targets", sa.column("tags", sa.JSON()))
    waitlist = sa.table(
        "waitlist_entries",
        sa.column("target_id", sa.String(length=36)),
        sa.column("tag", sa.String(length=64)),
        sa.column("status", sa.String(length=16)),
    )
    op.execute(sa.update(targets).values(tags=[]))
    op.execute(
        sa.update(waitlist)
        .where(
            waitlist.c.target_id.is_(None),
            waitlist.c.tag.is_not(None),
            waitlist.c.status.in_(("waiting", "processing")),
        )
        .values(status="cancelled")
    )


def downgrade() -> None:
    # Removed tag data and cancelled tag-only queues cannot be reconstructed.
    pass
