"""add fight_percentage to fights

Revision ID: 0021
Revises: 0020
Create Date: 2026-07-02
"""

import sqlalchemy as sa

from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("fights", sa.Column("fight_percentage", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("fights", "fight_percentage")
