"""add droptimizer_sim_runs.gear_refresh

Revision ID: 0077
Revises: 0076
Create Date: 2026-08-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0077"
down_revision = "0076"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "droptimizer_sim_runs",
        sa.Column("gear_refresh", sa.JSON(), nullable=False, server_default="[]"),
    )


def downgrade() -> None:
    op.drop_column("droptimizer_sim_runs", "gear_refresh")
