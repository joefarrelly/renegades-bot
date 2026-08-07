"""add weekly_vaults prey_clears/weekly_quest_clears

Revision ID: 0086
Revises: 0085
Create Date: 2026-08-07
"""

import sqlalchemy as sa
from alembic import op

revision = "0086"
down_revision = "0085"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("weekly_vaults", sa.Column("prey_clears", sa.JSON(), nullable=True))
    op.add_column(
        "weekly_vaults", sa.Column("weekly_quest_clears", sa.JSON(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("weekly_vaults", "weekly_quest_clears")
    op.drop_column("weekly_vaults", "prey_clears")
