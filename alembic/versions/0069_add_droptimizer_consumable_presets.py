"""add droptimizer_consumable_presets

Revision ID: 0069
Revises: 0068
Create Date: 2026-07-28
"""

import sqlalchemy as sa
from alembic import op

revision = "0069"
down_revision = "0068"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "droptimizer_consumable_presets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("wow_class", sa.String(30), nullable=False),
        sa.Column("spec", sa.String(30), nullable=False),
        sa.Column("flask", sa.String(100), nullable=True),
        sa.Column("food", sa.String(100), nullable=True),
        sa.Column("potion", sa.String(100), nullable=True),
        sa.Column("augmentation", sa.String(100), nullable=True),
        sa.UniqueConstraint("wow_class", "spec"),
    )


def downgrade() -> None:
    op.drop_table("droptimizer_consumable_presets")
