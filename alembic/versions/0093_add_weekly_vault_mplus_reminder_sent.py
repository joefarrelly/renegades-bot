"""add weekly_vaults.mplus_reminder_sent

Revision ID: 0093
Revises: 0092
Create Date: 2026-08-08
"""

import sqlalchemy as sa
from alembic import op

revision = "0093"
down_revision = "0092"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "weekly_vaults",
        sa.Column(
            "mplus_reminder_sent",
            sa.Boolean(),
            nullable=False,
            server_default="false",
        ),
    )


def downgrade() -> None:
    op.drop_column("weekly_vaults", "mplus_reminder_sent")
