"""add healing to fight_raw_events

Revision ID: 0020
Revises: 0019
Create Date: 2026-07-02
"""

import sqlalchemy as sa

from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "fight_raw_events",
        sa.Column("healing", sa.JSON(), nullable=False, server_default="[]"),
    )


def downgrade() -> None:
    op.drop_column("fight_raw_events", "healing")
