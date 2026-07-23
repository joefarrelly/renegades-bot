"""add discord_display_name to season_surveys

Revision ID: 0011
Revises: 0010
Create Date: 2026-06-30
"""

import sqlalchemy as sa

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "season_surveys",
        sa.Column("discord_display_name", sa.String(100), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("season_surveys", "discord_display_name")
