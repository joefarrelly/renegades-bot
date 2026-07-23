"""add ability_cooldown_exports

Revision ID: 0034
Revises: 0033
Create Date: 2026-07-04
"""

import sqlalchemy as sa

from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ability_cooldown_exports",
        sa.Column("name", sa.String(100), primary_key=True),
        sa.Column("cooldown_seconds", sa.Integer(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("ability_cooldown_exports")
