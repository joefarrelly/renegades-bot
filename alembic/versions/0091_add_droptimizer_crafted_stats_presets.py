"""add droptimizer_crafted_stats_presets

Revision ID: 0091
Revises: 0090
Create Date: 2026-08-08
"""

import sqlalchemy as sa
from alembic import op

revision = "0091"
down_revision = "0090"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "droptimizer_crafted_stats_presets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("wow_class", sa.String(30), nullable=False),
        sa.Column("spec", sa.String(30), nullable=False),
        sa.Column("preferred_stats", sa.String(20), nullable=False),
        sa.UniqueConstraint("wow_class", "spec"),
    )


def downgrade() -> None:
    op.drop_table("droptimizer_crafted_stats_presets")
