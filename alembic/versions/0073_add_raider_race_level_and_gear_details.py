"""add raiders.race/level, raider_current_gear.bonus_ids/gem_ids/enchant_id

Revision ID: 0073
Revises: 0072
Create Date: 2026-07-30
"""

import sqlalchemy as sa
from alembic import op

revision = "0073"
down_revision = "0072"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("raiders", sa.Column("race", sa.String(30), nullable=True))
    op.add_column("raiders", sa.Column("level", sa.Integer(), nullable=True))
    op.add_column(
        "raider_current_gear", sa.Column("bonus_ids", sa.JSON(), nullable=True)
    )
    op.add_column("raider_current_gear", sa.Column("gem_ids", sa.JSON(), nullable=True))
    op.add_column(
        "raider_current_gear", sa.Column("enchant_id", sa.Integer(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("raider_current_gear", "enchant_id")
    op.drop_column("raider_current_gear", "gem_ids")
    op.drop_column("raider_current_gear", "bonus_ids")
    op.drop_column("raiders", "level")
    op.drop_column("raiders", "race")
