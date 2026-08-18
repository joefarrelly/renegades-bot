"""add qe_upgrade_finder_sims mythic/heroic report ids

Revision ID: 0115
Revises: 0114
Create Date: 2026-08-18
"""

import sqlalchemy as sa
from alembic import op

revision = "0115"
down_revision = "0114"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "qe_upgrade_finder_sims",
        sa.Column("mythic_report_id", sa.String(length=30), nullable=True),
    )
    op.add_column(
        "qe_upgrade_finder_sims",
        sa.Column("heroic_report_id", sa.String(length=30), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("qe_upgrade_finder_sims", "heroic_report_id")
    op.drop_column("qe_upgrade_finder_sims", "mythic_report_id")
