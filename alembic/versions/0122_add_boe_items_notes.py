"""add boe_items.notes

Revision ID: 0122
Revises: 0121
Create Date: 2026-08-20
"""

import sqlalchemy as sa
from alembic import op

revision = "0122"
down_revision = "0121"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "boe_items",
        sa.Column("notes", sa.String(length=200), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("boe_items", "notes")
