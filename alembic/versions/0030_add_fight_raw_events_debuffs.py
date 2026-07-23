"""add fight_raw_events.debuffs

Revision ID: 0030
Revises: 0029
Create Date: 2026-07-03
"""

import sqlalchemy as sa

from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "fight_raw_events",
        sa.Column(
            "debuffs",
            sa.JSON(),
            nullable=False,
            server_default="[]",
        ),
    )


def downgrade() -> None:
    op.drop_column("fight_raw_events", "debuffs")
