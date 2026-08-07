"""add guild_cut_deposited/guild_cut_deposited_at to boe_items

Revision ID: 0078
Revises: 0077
Create Date: 2026-08-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0078"
down_revision = "0077"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "boe_items",
        sa.Column(
            "guild_cut_deposited",
            sa.Boolean(),
            nullable=False,
            server_default="false",
        ),
    )
    op.add_column(
        "boe_items",
        sa.Column("guild_cut_deposited_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("boe_items", "guild_cut_deposited_at")
    op.drop_column("boe_items", "guild_cut_deposited")
