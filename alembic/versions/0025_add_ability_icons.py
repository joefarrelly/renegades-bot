"""add ability_icons

Revision ID: 0025
Revises: 0024
Create Date: 2026-07-03
"""

import sqlalchemy as sa

from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ability_icons",
        sa.Column("name", sa.String(100), primary_key=True),
        sa.Column("ability_id", sa.Integer(), nullable=True),
        sa.Column("icon", sa.String(200), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("ability_icons")
