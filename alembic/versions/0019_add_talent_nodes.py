"""add talent_nodes

Revision ID: 0019
Revises: 0018
Create Date: 2026-07-02
"""

import sqlalchemy as sa

from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "talent_nodes",
        sa.Column("node_id", sa.Integer(), nullable=False),
        sa.Column("ability_name", sa.String(100), nullable=False),
        sa.PrimaryKeyConstraint("node_id"),
    )


def downgrade() -> None:
    op.drop_table("talent_nodes")
