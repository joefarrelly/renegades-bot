"""add fight_raw_events table

Revision ID: 0016
Revises: 0015
Create Date: 2026-07-01
"""

import sqlalchemy as sa

from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "fight_raw_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("fight_id", sa.Integer(), nullable=False),
        sa.Column("deaths", sa.JSON(), nullable=False),
        sa.Column("damage_taken", sa.JSON(), nullable=False),
        sa.Column("casts", sa.JSON(), nullable=False),
        sa.Column("buffs", sa.JSON(), nullable=False),
        sa.Column("player_details", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["fight_id"], ["fights.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("fight_id"),
    )


def downgrade() -> None:
    op.drop_table("fight_raw_events")
