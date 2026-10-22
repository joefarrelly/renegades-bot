"""add raider_current_gear venomforged

Revision ID: 0135
Revises: 0134
Create Date: 2026-10-22
"""

import sqlalchemy as sa
from alembic import op

revision = "0135"
down_revision = "0134"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "raider_current_gear",
        sa.Column(
            "venomforged", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )


def downgrade() -> None:
    op.drop_column("raider_current_gear", "venomforged")
