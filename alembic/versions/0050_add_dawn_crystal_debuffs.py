"""add dawn_crystal_debuffs to fight_raw_events

Revision ID: 0050
Revises: 0049
Create Date: 2026-07-10
"""

import sqlalchemy as sa

from alembic import op

revision = "0050"
down_revision = "0049"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "fight_raw_events",
        sa.Column("dawn_crystal_debuffs", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("fight_raw_events", "dawn_crystal_debuffs")
