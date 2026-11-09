"""add raider_current_gear socket_count

Revision ID: 0139
Revises: 0138
Create Date: 2026-11-09
"""

import sqlalchemy as sa
from alembic import op

revision = "0139"
down_revision = "0138"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "raider_current_gear",
        sa.Column("socket_count", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("raider_current_gear", "socket_count")
