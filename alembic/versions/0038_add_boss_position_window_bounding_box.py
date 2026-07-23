"""add fixed calibrated bounding box to boss_position_windows

Revision ID: 0038
Revises: 0037
Create Date: 2026-07-05
"""

import sqlalchemy as sa

from alembic import op

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "boss_position_windows",
        sa.Column("bounding_box", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("boss_position_windows", "bounding_box")
