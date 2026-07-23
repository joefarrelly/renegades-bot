"""add applications table

Revision ID: 0009
Revises: 0008
Create Date: 2026-06-30
"""

import sqlalchemy as sa

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "applications",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("discord_id", sa.String(20), nullable=False),
        sa.Column("discord_username", sa.String(100), nullable=False),
        sa.Column("character_name", sa.String(50), nullable=False),
        sa.Column("raider_status", sa.String(20), nullable=False),
        sa.Column("wow_class", sa.String(30), nullable=False),
        sa.Column("role", sa.String(20), nullable=False),
        sa.Column("off_specs", sa.String(500), nullable=True),
        sa.Column("alts", sa.String(500), nullable=True),
        sa.Column("feedback", sa.String(2000), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("applications")
