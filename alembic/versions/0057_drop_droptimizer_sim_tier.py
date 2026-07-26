"""drop droptimizer_sims.tier_id

Revision ID: 0057
Revises: 0056
Create Date: 2026-07-26
"""

import sqlalchemy as sa
from alembic import op

revision = "0057"
down_revision = "0056"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("droptimizer_sims", "tier_id")


def downgrade() -> None:
    op.add_column(
        "droptimizer_sims",
        sa.Column("tier_id", sa.Integer(), sa.ForeignKey("tiers.id"), nullable=True),
    )
