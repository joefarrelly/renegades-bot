"""remove spec-reference droptimizer sims

Revision ID: 0074
Revises: 0073
Create Date: 2026-07-31
"""

import sqlalchemy as sa
from alembic import op

revision = "0074"
down_revision = "0073"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DELETE FROM droptimizer_sims WHERE scope = 'spec'")
    op.drop_column("droptimizer_sims", "scope")
    op.drop_column("droptimizer_sims", "hero_subtree_id")
    op.alter_column("droptimizer_sims", "raider_id", nullable=False)
    op.drop_table("simc_default_profiles")


def downgrade() -> None:
    op.create_table(
        "simc_default_profiles",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("filename", sa.String(100), nullable=False, unique=True),
        sa.Column("label", sa.String(100), nullable=False),
        sa.Column("season", sa.String(20), nullable=False),
        sa.Column("raw_text", sa.Text(), nullable=False),
        sa.Column("source_url", sa.String(300), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.alter_column("droptimizer_sims", "raider_id", nullable=True)
    op.add_column(
        "droptimizer_sims", sa.Column("hero_subtree_id", sa.Integer(), nullable=True)
    )
    op.add_column(
        "droptimizer_sims",
        sa.Column("scope", sa.String(10), nullable=False, server_default="raider"),
    )
