"""add fight_raw_events.death_only_ability_names

Revision ID: 0124
Revises: 0123
Create Date: 2026-08-20
"""

import sqlalchemy as sa
from alembic import op

revision = "0124"
down_revision = "0123"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "fight_raw_events",
        sa.Column(
            "death_only_ability_names",
            sa.JSON(),
            nullable=False,
            server_default="[]",
        ),
    )


def downgrade() -> None:
    op.drop_column("fight_raw_events", "death_only_ability_names")
