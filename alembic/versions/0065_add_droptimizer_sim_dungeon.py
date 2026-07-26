"""add droptimizer_sims.dungeon

Revision ID: 0065
Revises: 0064
Create Date: 2026-07-26
"""

import sqlalchemy as sa
from alembic import op

revision = "0065"
down_revision = "0064"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "droptimizer_sims",
        sa.Column("dungeon", sa.String(length=50), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("droptimizer_sims", "dungeon")
