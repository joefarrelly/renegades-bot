"""add simc_talent_presets

Revision ID: 0071
Revises: 0070
Create Date: 2026-07-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0071"
down_revision = "0070"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "simc_talent_presets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("wow_class", sa.String(30), nullable=False),
        sa.Column("spec", sa.String(30), nullable=False),
        sa.Column("talent_string", sa.Text(), nullable=False),
        sa.UniqueConstraint("wow_class", "spec"),
    )


def downgrade() -> None:
    op.drop_table("simc_talent_presets")
