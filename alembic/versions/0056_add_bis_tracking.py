"""add droptimizer_sims and raider_seen_items

Revision ID: 0056
Revises: 0055
Create Date: 2026-07-25
"""

import sqlalchemy as sa
from alembic import op

revision = "0056"
down_revision = "0055"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "droptimizer_sims",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("report_id", sa.String(30), nullable=False),
        sa.Column("scope", sa.String(10), nullable=False),
        sa.Column("source", sa.String(12), nullable=False),
        sa.Column("wow_class", sa.String(30), nullable=False),
        sa.Column("spec", sa.String(30), nullable=False),
        sa.Column(
            "raider_id",
            sa.Integer(),
            sa.ForeignKey("raiders.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("tier_id", sa.Integer(), sa.ForeignKey("tiers.id"), nullable=False),
        sa.Column("character_name", sa.String(50), nullable=False),
        sa.Column("baseline_dps", sa.Float(), nullable=False),
        sa.Column("simmed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("imported_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("results", sa.JSON(), nullable=False),
        sa.UniqueConstraint("report_id"),
    )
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


def downgrade() -> None:
    op.drop_table("raider_seen_items")
    op.drop_table("droptimizer_sims")
