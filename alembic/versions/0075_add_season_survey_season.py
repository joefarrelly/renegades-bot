"""add season_surveys.season

Revision ID: 0075
Revises: 0074
Create Date: 2026-08-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0075"
down_revision = "0074"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "season_surveys", sa.Column("season", sa.String(length=50), nullable=True)
    )
    # Every row that exists today predates this column, so it predates Season 2 too -- backfill
    # them all to whichever Tier.season is currently the highest (a plain string sort, matching
    # the "default to newest season" idiom used elsewhere, e.g. checks.py:_kills_context).
    op.execute(
        """
        UPDATE season_surveys
        SET season = (SELECT season FROM tiers ORDER BY season DESC LIMIT 1)
        WHERE season IS NULL
        """
    )


def downgrade() -> None:
    op.drop_column("season_surveys", "season")
