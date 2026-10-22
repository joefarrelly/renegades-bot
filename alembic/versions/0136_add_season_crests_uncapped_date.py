"""add seasons crests_uncapped_date

Revision ID: 0136
Revises: 0135
Create Date: 2026-10-22
"""

import sqlalchemy as sa
from alembic import op

revision = "0136"
down_revision = "0135"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "seasons",
        sa.Column("crests_uncapped_date", sa.Date(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("seasons", "crests_uncapped_date")
