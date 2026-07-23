"""add wowaudit_raids

Revision ID: 0045
Revises: 0044
Create Date: 2026-07-06
"""

import sqlalchemy as sa

from alembic import op

revision = "0045"
down_revision = "0044"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "wowaudit_raids",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("wowaudit_id", sa.Integer(), nullable=False, unique=True),
        sa.Column("date", sa.String(10), nullable=False),
        sa.Column("start_time", sa.String(5), nullable=False),
        sa.Column("end_time", sa.String(5), nullable=False),
        sa.Column("instance", sa.String(100), nullable=False),
        sa.Column("difficulty", sa.String(20), nullable=False),
        sa.Column("signups", sa.JSON(), nullable=False),
        sa.Column("encounters", sa.JSON(), nullable=False),
        sa.Column("boss_order", sa.JSON(), nullable=True),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("wowaudit_raids")
