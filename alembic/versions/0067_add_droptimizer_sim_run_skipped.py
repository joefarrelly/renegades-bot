"""add droptimizer_sim_runs.skipped

Revision ID: 0067
Revises: 0066
Create Date: 2026-07-27
"""

import sqlalchemy as sa
from alembic import op

revision = "0067"
down_revision = "0066"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "droptimizer_sim_runs",
        sa.Column("skipped", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("droptimizer_sim_runs", "skipped")
