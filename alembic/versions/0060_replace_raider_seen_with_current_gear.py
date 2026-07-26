"""replace raider_seen_items with raider_current_gear

Revision ID: 0060
Revises: 0059
Create Date: 2026-07-26
"""

import sqlalchemy as sa
from alembic import op

revision = "0060"
down_revision = "0059"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_table("raider_seen_items")
    op.create_table(
        "raider_current_gear",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "raider_id",
            sa.Integer(),
            sa.ForeignKey("raiders.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("slot", sa.String(20), nullable=False),
        sa.Column("item_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("item_level", sa.Integer(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("raider_id", "slot"),
    )


def downgrade() -> None:
    op.drop_table("raider_current_gear")
    op.create_table(
        "raider_seen_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "raider_id",
            sa.Integer(),
            sa.ForeignKey("raiders.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("item_id", sa.Integer(), nullable=False),
        sa.Column("slot", sa.String(20), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("raider_id", "item_id", "slot"),
    )
