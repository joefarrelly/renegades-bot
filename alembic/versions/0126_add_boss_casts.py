"""add fight_raw_events.boss_casts/boss_cast_ability_names

Revision ID: 0126
Revises: 0125
Create Date: 2026-08-24
"""

import sqlalchemy as sa
from alembic import op

revision = "0126"
down_revision = "0125"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "fight_raw_events",
        sa.Column(
            "boss_casts",
            sa.JSON(),
            nullable=False,
            server_default="[]",
        ),
    )
    op.add_column(
        "fight_raw_events",
        sa.Column(
            "boss_cast_ability_names",
            sa.JSON(),
            nullable=False,
            server_default="[]",
        ),
    )


def downgrade() -> None:
    op.drop_column("fight_raw_events", "boss_cast_ability_names")
    op.drop_column("fight_raw_events", "boss_casts")
