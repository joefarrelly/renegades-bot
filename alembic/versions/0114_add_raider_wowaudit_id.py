"""add raiders.wowaudit_id

Revision ID: 0114
Revises: 0113
Create Date: 2026-08-18
"""

import sqlalchemy as sa
from alembic import op

revision = "0114"
down_revision = "0113"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("raiders", sa.Column("wowaudit_id", sa.Integer(), nullable=True))
    op.create_unique_constraint("uq_raiders_wowaudit_id", "raiders", ["wowaudit_id"])


def downgrade() -> None:
    op.drop_constraint("uq_raiders_wowaudit_id", "raiders", type_="unique")
    op.drop_column("raiders", "wowaudit_id")
