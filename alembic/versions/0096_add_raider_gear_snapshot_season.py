"""add raider_gear_snapshots.season

Revision ID: 0096
Revises: 0095
Create Date: 2026-08-09
"""

import sqlalchemy as sa
from alembic import op

revision = "0096"
down_revision = "0095"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "raider_gear_snapshots",
        sa.Column("season", sa.String(length=20), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("raider_gear_snapshots", "season")
