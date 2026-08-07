"""add droptimizer_sims.hero_subtree_id

Revision ID: 0066
Revises: 0065
Create Date: 2026-07-26
"""

import sqlalchemy as sa
from alembic import op

revision = "0066"
down_revision = "0065"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "droptimizer_sims",
        sa.Column("hero_subtree_id", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("droptimizer_sims", "hero_subtree_id")
