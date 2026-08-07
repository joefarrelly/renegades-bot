"""add raider_current_gear.tier

Revision ID: 0062
Revises: 0061
Create Date: 2026-07-26
"""

import sqlalchemy as sa
from alembic import op

revision = "0062"
down_revision = "0061"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "raider_current_gear",
        sa.Column("tier", sa.Boolean(), nullable=False, server_default="false"),
    )


def downgrade() -> None:
    op.drop_column("raider_current_gear", "tier")
