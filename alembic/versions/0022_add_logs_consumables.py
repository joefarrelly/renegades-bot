"""add logs_consumables

Revision ID: 0022
Revises: 0021
Create Date: 2026-07-02
"""

import sqlalchemy as sa

from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "logs_consumables",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("cooldown_seconds", sa.Integer(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("logs_consumables")
