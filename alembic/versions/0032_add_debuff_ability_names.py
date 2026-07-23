"""add fight_raw_events.debuff_ability_names

Revision ID: 0032
Revises: 0031
Create Date: 2026-07-03
"""

import sqlalchemy as sa

from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "fight_raw_events",
        sa.Column(
            "debuff_ability_names",
            sa.JSON(),
            nullable=False,
            server_default="[]",
        ),
    )


def downgrade() -> None:
    op.drop_column("fight_raw_events", "debuff_ability_names")
