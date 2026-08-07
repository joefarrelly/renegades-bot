"""add weekly_vaults special_assignment_clears/stormarion_clears

Revision ID: 0089
Revises: 0088
Create Date: 2026-08-07
"""

import sqlalchemy as sa
from alembic import op

revision = "0089"
down_revision = "0088"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "weekly_vaults",
        sa.Column("special_assignment_clears", sa.JSON(), nullable=True),
    )
    op.add_column(
        "weekly_vaults", sa.Column("stormarion_clears", sa.JSON(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("weekly_vaults", "stormarion_clears")
    op.drop_column("weekly_vaults", "special_assignment_clears")
