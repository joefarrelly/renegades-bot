"""add weekly_vaults purging_the_vaults_clears

Revision ID: 0134
Revises: 0133
Create Date: 2026-10-19
"""

import sqlalchemy as sa
from alembic import op

revision = "0134"
down_revision = "0133"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "weekly_vaults",
        sa.Column("purging_the_vaults_clears", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("weekly_vaults", "purging_the_vaults_clears")
