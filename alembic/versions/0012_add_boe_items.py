"""add boe_items table

Revision ID: 0012
Revises: 0011
Create Date: 2026-06-30
"""

import sqlalchemy as sa

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "boe_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "raider_id", sa.Integer(), sa.ForeignKey("raiders.id"), nullable=False
        ),
        sa.Column("armour_type", sa.String(20), nullable=False),
        sa.Column("slot", sa.String(20), nullable=False),
        sa.Column("looted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sale_amount", sa.Integer(), nullable=True),
        sa.Column("sold_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "notification_sent", sa.Boolean(), nullable=False, server_default="false"
        ),
        sa.Column("gold_traded", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("gold_traded_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("boe_items")
