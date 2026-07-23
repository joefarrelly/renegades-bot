"""add termination_matrix_buffs to fight_raw_events

Revision ID: 0049
Revises: 0048
Create Date: 2026-07-10
"""

import sqlalchemy as sa

from alembic import op

revision = "0049"
down_revision = "0048"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "fight_raw_events",
        sa.Column("termination_matrix_buffs", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("fight_raw_events", "termination_matrix_buffs")
