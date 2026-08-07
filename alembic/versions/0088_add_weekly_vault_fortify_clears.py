"""add weekly_vaults fortify_clears

Revision ID: 0088
Revises: 0087
Create Date: 2026-08-07
"""

import sqlalchemy as sa
from alembic import op

revision = "0088"
down_revision = "0087"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "weekly_vaults", sa.Column("fortify_clears", sa.JSON(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("weekly_vaults", "fortify_clears")
