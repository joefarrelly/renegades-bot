"""add qe_upgrade_finder_runs.gear_refresh

Revision ID: 0119
Revises: 0118
Create Date: 2026-08-19
"""

import sqlalchemy as sa
from alembic import op

revision = "0119"
down_revision = "0118"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "qe_upgrade_finder_runs",
        sa.Column("gear_refresh", sa.JSON(), nullable=False, server_default="[]"),
    )


def downgrade() -> None:
    op.drop_column("qe_upgrade_finder_runs", "gear_refresh")
