"""add termination_matrix_casts/interrupts to fight_raw_events

Revision ID: 0052
Revises: 0051
Create Date: 2026-07-11
"""

import sqlalchemy as sa

from alembic import op

revision = "0052"
down_revision = "0051"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "fight_raw_events",
        sa.Column("termination_matrix_casts", sa.JSON(), nullable=True),
    )
    op.add_column(
        "fight_raw_events",
        sa.Column("termination_matrix_interrupts", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("fight_raw_events", "termination_matrix_interrupts")
    op.drop_column("fight_raw_events", "termination_matrix_casts")
