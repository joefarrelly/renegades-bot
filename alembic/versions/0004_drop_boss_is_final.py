"""drop boss is_final column

Revision ID: 0004
Revises: 0003
Create Date: 2026-06-29
"""

import sqlalchemy as sa

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("bosses", "is_final")


def downgrade() -> None:
    op.add_column(
        "bosses",
        sa.Column("is_final", sa.Boolean(), nullable=False, server_default="false"),
    )
