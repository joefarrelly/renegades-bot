"""add boe_items.season

Revision ID: 0076
Revises: 0075
Create Date: 2026-08-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0076"
down_revision = "0075"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("boe_items", sa.Column("season", sa.String(length=50), nullable=True))
    # Same backfill reasoning as 0075_add_season_survey_season -- every row that exists today
    # predates this column and this predates Season 2.
    op.execute(
        """
        UPDATE boe_items
        SET season = (SELECT season FROM tiers ORDER BY season DESC LIMIT 1)
        WHERE season IS NULL
        """
    )


def downgrade() -> None:
    op.drop_column("boe_items", "season")
