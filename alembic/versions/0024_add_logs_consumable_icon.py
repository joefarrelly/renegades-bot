"""add logs_consumables ability_id/icon

Revision ID: 0024
Revises: 0023
Create Date: 2026-07-02
"""

import sqlalchemy as sa

from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "logs_consumables", sa.Column("ability_id", sa.Integer(), nullable=True)
    )
    op.add_column("logs_consumables", sa.Column("icon", sa.String(200), nullable=True))


def downgrade() -> None:
    op.drop_column("logs_consumables", "icon")
    op.drop_column("logs_consumables", "ability_id")
