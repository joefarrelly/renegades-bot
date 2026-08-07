"""add weekly_vaults world_baseline/world_clears

Revision ID: 0085
Revises: 0084
Create Date: 2026-08-07
"""

import sqlalchemy as sa
from alembic import op

revision = "0085"
down_revision = "0084"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "weekly_vaults", sa.Column("world_baseline", sa.JSON(), nullable=True)
    )
    op.add_column("weekly_vaults", sa.Column("world_clears", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("weekly_vaults", "world_clears")
    op.drop_column("weekly_vaults", "world_baseline")
