"""add raider_gear_snapshots

Revision ID: 0095
Revises: 0094
Create Date: 2026-08-09
"""

import sqlalchemy as sa
from alembic import op

revision = "0095"
down_revision = "0094"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "raider_gear_snapshots",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "raider_id",
            sa.Integer(),
            sa.ForeignKey("raiders.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("equipped_item_level", sa.Integer(), nullable=False),
        sa.UniqueConstraint("raider_id", "date"),
    )


def downgrade() -> None:
    op.drop_table("raider_gear_snapshots")
