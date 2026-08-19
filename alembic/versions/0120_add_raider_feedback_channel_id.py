"""add raiders.feedback_channel_id

Revision ID: 0120
Revises: 0119
Create Date: 2026-08-19
"""

import sqlalchemy as sa
from alembic import op

revision = "0120"
down_revision = "0119"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "raiders",
        sa.Column("feedback_channel_id", sa.String(length=20), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("raiders", "feedback_channel_id")
