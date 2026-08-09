"""add mounts.order

Revision ID: 0106
Revises: 0105
Create Date: 2026-08-09
"""

import sqlalchemy as sa
from alembic import op

revision = "0106"
down_revision = "0105"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "mounts", sa.Column("order", sa.Integer(), nullable=False, server_default="0")
    )
    # Backfill existing mounts to their current id order, so the switch from the old
    # name-sort to order-sort doesn't reshuffle the checks/#mounts tab on deploy.
    op.execute(
        """
        UPDATE mounts
        SET "order" = sub.rn
        FROM (SELECT id, ROW_NUMBER() OVER (ORDER BY id) - 1 AS rn FROM mounts) AS sub
        WHERE mounts.id = sub.id
        """
    )
    op.alter_column("mounts", "order", server_default=None)


def downgrade() -> None:
    op.drop_column("mounts", "order")
