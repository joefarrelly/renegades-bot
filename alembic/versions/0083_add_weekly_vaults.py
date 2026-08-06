"""add weekly_vaults

Revision ID: 0083
Revises: 0082
Create Date: 2026-08-06
"""

import sqlalchemy as sa
from alembic import op

revision = "0083"
down_revision = "0082"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "weekly_vaults",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "raider_id",
            sa.Integer(),
            sa.ForeignKey("raiders.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("week_start", sa.Date(), nullable=False),
        sa.Column("raid_kills", sa.JSON(), nullable=True),
        sa.Column("mplus_runs", sa.JSON(), nullable=True),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("raider_id", "week_start"),
    )


def downgrade() -> None:
    op.drop_table("weekly_vaults")
