"""add weekly_vaults.season

Revision ID: 0084
Revises: 0083
Create Date: 2026-08-06
"""

import sqlalchemy as sa
from alembic import op

revision = "0084"
down_revision = "0083"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "weekly_vaults", sa.Column("season", sa.String(length=20), nullable=True)
    )
    # Backfill already-synced rows -- every one of them was written before this column existed,
    # so they're all from whatever season was newest at the time, which is still the newest
    # season now (no season has rolled over since this feature shipped).
    op.execute(
        """
        UPDATE weekly_vaults
        SET season = (SELECT season FROM tiers ORDER BY season DESC LIMIT 1)
        """
    )


def downgrade() -> None:
    op.drop_column("weekly_vaults", "season")
