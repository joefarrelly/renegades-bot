"""add ability_id to ability_cooldown_exports

Revision ID: 0042
Revises: 0041
Create Date: 2026-07-05
"""

import sqlalchemy as sa

from alembic import op

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "ability_cooldown_exports",
        sa.Column("ability_id", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("ability_cooldown_exports", "ability_id")
