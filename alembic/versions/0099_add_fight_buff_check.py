"""add buff_check cache column to fights

Revision ID: 0099
Revises: 0098
Create Date: 2026-08-09
"""

import sqlalchemy as sa
from alembic import op

revision = "0099"
down_revision = "0098"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("fights", sa.Column("buff_check", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("fights", "buff_check")
