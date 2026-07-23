"""rename applications to season_surveys

Revision ID: 0010
Revises: 0009
Create Date: 2026-06-30
"""

import sqlalchemy as sa

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.rename_table("applications", "season_surveys")
    op.alter_column("season_surveys", "character_name", new_column_name="ingame_name")
    op.drop_column("season_surveys", "raider_status")


def downgrade() -> None:
    op.add_column(
        "season_surveys", sa.Column("raider_status", sa.String(20), nullable=True)
    )
    op.alter_column("season_surveys", "ingame_name", new_column_name="character_name")
    op.rename_table("season_surveys", "applications")
