"""add owner_name to warcraftlogs_reports

Revision ID: 0017
Revises: 0016
Create Date: 2026-07-01
"""

import sqlalchemy as sa

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "warcraftlogs_reports", sa.Column("owner_name", sa.String(100), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("warcraftlogs_reports", "owner_name")
