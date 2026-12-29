"""add agent build identity columns

Revision ID: 20261229_01
Revises: 20261228_02
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261229_01"
down_revision: str | Sequence[str] | None = "20261228_02"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("agents") as batch:
        batch.add_column(sa.Column("agent_build_id", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("agent_sha256", sa.String(length=64), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("agents") as batch:
        batch.drop_column("agent_sha256")
        batch.drop_column("agent_build_id")
