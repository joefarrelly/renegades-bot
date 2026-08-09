"""add required_enchants

Revision ID: 0111
Revises: 0110
Create Date: 2026-08-09
"""

import sqlalchemy as sa
from alembic import op

revision = "0111"
down_revision = "0110"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "required_enchants",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("slot", sa.String(20), nullable=False),
        sa.Column("rank2_enchant_ids", sa.JSON(), nullable=False),
        sa.Column("rank1_enchant_ids", sa.JSON(), nullable=False),
        sa.UniqueConstraint("slot"),
    )


def downgrade() -> None:
    op.drop_table("required_enchants")
