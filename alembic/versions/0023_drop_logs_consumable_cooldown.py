"""drop logs_consumables.cooldown_seconds

Revision ID: 0023
Revises: 0022
Create Date: 2026-07-02
"""

import sqlalchemy as sa

from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("logs_consumables", "cooldown_seconds")


def downgrade() -> None:
    op.add_column(
        "logs_consumables", sa.Column("cooldown_seconds", sa.Integer(), nullable=True)
    )
