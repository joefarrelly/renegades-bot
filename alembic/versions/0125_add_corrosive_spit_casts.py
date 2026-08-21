"""add fight_raw_events.corrosive_spit_casts

Revision ID: 0125
Revises: 0124
Create Date: 2026-08-21
"""

import sqlalchemy as sa
from alembic import op

revision = "0125"
down_revision = "0124"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "fight_raw_events",
        sa.Column(
            "corrosive_spit_casts",
            sa.JSON(),
            nullable=False,
            server_default="[]",
        ),
    )


def downgrade() -> None:
    op.drop_column("fight_raw_events", "corrosive_spit_casts")
