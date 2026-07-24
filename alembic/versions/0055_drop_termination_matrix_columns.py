"""drop termination_matrix columns from fight_raw_events

Revision ID: 0055
Revises: 0054
Create Date: 2026-07-23
"""

import sqlalchemy as sa

from alembic import op

revision = "0055"
down_revision = "0054"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("fight_raw_events", "termination_matrix_interrupts")
    op.drop_column("fight_raw_events", "termination_matrix_casts")
    op.drop_column("fight_raw_events", "termination_matrix_buffs")


def downgrade() -> None:
    op.add_column(
        "fight_raw_events",
        sa.Column("termination_matrix_buffs", sa.JSON(), nullable=True),
    )
    op.add_column(
        "fight_raw_events",
        sa.Column("termination_matrix_casts", sa.JSON(), nullable=True),
    )
    op.add_column(
        "fight_raw_events",
        sa.Column("termination_matrix_interrupts", sa.JSON(), nullable=True),
    )
