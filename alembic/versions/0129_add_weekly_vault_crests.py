"""add weekly_vaults.hero_crests_earned / myth_crests_earned

Revision ID: 0129
Revises: 0128
Create Date: 2026-09-21
"""

import sqlalchemy as sa
from alembic import op

revision = "0129"
down_revision = "0128"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "weekly_vaults", sa.Column("hero_crests_earned", sa.Integer(), nullable=True)
    )
    op.add_column(
        "weekly_vaults", sa.Column("myth_crests_earned", sa.Integer(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("weekly_vaults", "myth_crests_earned")
    op.drop_column("weekly_vaults", "hero_crests_earned")
