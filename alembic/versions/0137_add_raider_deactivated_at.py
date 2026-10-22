"""add raiders deactivated_at

Revision ID: 0137
Revises: 0136
Create Date: 2026-10-22
"""

import sqlalchemy as sa
from alembic import op

revision = "0137"
down_revision = "0136"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "raiders",
        sa.Column("deactivated_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("raiders", "deactivated_at")
