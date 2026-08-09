"""add expansions.blizzard_expansion_id

Revision ID: 0108
Revises: 0107
Create Date: 2026-08-09
"""

import sqlalchemy as sa
from alembic import op

revision = "0108"
down_revision = "0107"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "expansions",
        sa.Column("blizzard_expansion_id", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("expansions", "blizzard_expansion_id")
