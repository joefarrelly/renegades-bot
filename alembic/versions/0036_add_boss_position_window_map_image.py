"""add map image to boss_position_windows

Revision ID: 0036
Revises: 0035
Create Date: 2026-07-04
"""

import sqlalchemy as sa

from alembic import op

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "boss_position_windows",
        sa.Column("map_image", sa.LargeBinary(), nullable=True),
    )
    op.add_column(
        "boss_position_windows",
        sa.Column("map_image_content_type", sa.String(100), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("boss_position_windows", "map_image_content_type")
    op.drop_column("boss_position_windows", "map_image")
