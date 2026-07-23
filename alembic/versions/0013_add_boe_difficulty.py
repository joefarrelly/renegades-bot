"""add difficulty to boe_items

Revision ID: 0013
Revises: 0012
Create Date: 2026-06-30
"""

import sqlalchemy as sa

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "boe_items",
        sa.Column("difficulty", sa.String(10), nullable=False, server_default="Mythic"),
    )


def downgrade() -> None:
    op.drop_column("boe_items", "difficulty")
