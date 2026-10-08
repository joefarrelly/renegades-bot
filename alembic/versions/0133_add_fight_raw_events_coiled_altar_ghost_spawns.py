"""add fight_raw_events.coiled_altar_ghost_spawns

Revision ID: 0133
Revises: 0132
Create Date: 2026-10-08
"""

import sqlalchemy as sa
from alembic import op

revision = "0133"
down_revision = "0132"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "fight_raw_events",
        sa.Column(
            "coiled_altar_ghost_spawns",
            sa.JSON(),
            nullable=False,
            server_default="[]",
        ),
    )


def downgrade() -> None:
    op.drop_column("fight_raw_events", "coiled_altar_ghost_spawns")
