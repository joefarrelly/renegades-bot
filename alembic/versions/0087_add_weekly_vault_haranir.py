"""add weekly_vaults haranir_baseline/haranir_clears/abundance_clears

Revision ID: 0087
Revises: 0086
Create Date: 2026-08-07
"""

import sqlalchemy as sa
from alembic import op

revision = "0087"
down_revision = "0086"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "weekly_vaults", sa.Column("haranir_baseline", sa.JSON(), nullable=True)
    )
    op.add_column(
        "weekly_vaults", sa.Column("haranir_clears", sa.JSON(), nullable=True)
    )
    op.add_column(
        "weekly_vaults", sa.Column("abundance_clears", sa.JSON(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("weekly_vaults", "abundance_clears")
    op.drop_column("weekly_vaults", "haranir_clears")
    op.drop_column("weekly_vaults", "haranir_baseline")
