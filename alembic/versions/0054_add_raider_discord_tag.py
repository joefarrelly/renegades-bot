"""add raiders.discord_tag

Revision ID: 0054
Revises: 0053
Create Date: 2026-07-11
"""

import sqlalchemy as sa

from alembic import op

revision = "0054"
down_revision = "0053"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "raiders", sa.Column("discord_tag", sa.String(length=50), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("raiders", "discord_tag")
