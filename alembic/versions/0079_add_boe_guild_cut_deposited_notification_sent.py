"""add guild_cut_deposited_notification_sent to boe_items

Revision ID: 0079
Revises: 0078
Create Date: 2026-08-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0079"
down_revision = "0078"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "boe_items",
        sa.Column(
            "guild_cut_deposited_notification_sent",
            sa.Boolean(),
            nullable=False,
            server_default="false",
        ),
    )


def downgrade() -> None:
    op.drop_column("boe_items", "guild_cut_deposited_notification_sent")
