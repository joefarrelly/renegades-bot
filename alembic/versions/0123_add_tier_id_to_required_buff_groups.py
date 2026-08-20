"""add tier_id to required_buff_groups

Revision ID: 0123
Revises: 0122
Create Date: 2026-08-20
"""

import sqlalchemy as sa
from alembic import op

revision = "0123"
down_revision = "0122"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "required_buff_groups",
        sa.Column(
            "tier_id",
            sa.Integer(),
            sa.ForeignKey("tiers.id"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("required_buff_groups", "tier_id")
