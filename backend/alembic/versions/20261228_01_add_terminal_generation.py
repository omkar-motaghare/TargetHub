"""add terminal connection generation

Revision ID: 20261228_01
Revises: 20261225_01
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261228_01"
down_revision: str | Sequence[str] | None = "20261225_01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("target_sessions") as batch_op:
        batch_op.add_column(
            sa.Column(
                "terminal_generation",
                sa.Integer(),
                nullable=False,
                server_default="0",
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("target_sessions") as batch_op:
        batch_op.drop_column("terminal_generation")
