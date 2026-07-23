"""add ignored to warcraftlogs_reports

Revision ID: 0018
Revises: 0017
Create Date: 2026-07-02
"""

import sqlalchemy as sa

from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "warcraftlogs_reports",
        sa.Column("ignored", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("warcraftlogs_reports", "ignored")
