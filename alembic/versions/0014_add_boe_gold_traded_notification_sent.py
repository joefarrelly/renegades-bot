"""add gold_traded_notification_sent to boe_items

Revision ID: 0014
Revises: 0013
Create Date: 2026-06-30
"""

import sqlalchemy as sa

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "boe_items",
        sa.Column(
            "gold_traded_notification_sent",
            sa.Boolean(),
            nullable=False,
            server_default="false",
        ),
    )


def downgrade() -> None:
    op.drop_column("boe_items", "gold_traded_notification_sent")
