"""replace independent crop width/height with a square zoom+offset model

Revision ID: 0039
Revises: 0038
Create Date: 2026-07-05
"""

import sqlalchemy as sa

from alembic import op

revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("boss_position_windows", "crop_x_pct")
    op.drop_column("boss_position_windows", "crop_y_pct")
    op.drop_column("boss_position_windows", "crop_width_pct")
    op.drop_column("boss_position_windows", "crop_height_pct")
    op.add_column(
        "boss_position_windows",
        sa.Column("map_image_width", sa.Integer(), nullable=True),
    )
    op.add_column(
        "boss_position_windows",
        sa.Column("map_image_height", sa.Integer(), nullable=True),
    )
    op.add_column(
        "boss_position_windows",
        sa.Column("zoom", sa.Float(), nullable=False, server_default="1"),
    )
    op.add_column(
        "boss_position_windows",
        sa.Column("offset_x_pct", sa.Float(), nullable=False, server_default="50"),
    )
    op.add_column(
        "boss_position_windows",
        sa.Column("offset_y_pct", sa.Float(), nullable=False, server_default="50"),
    )


def downgrade() -> None:
    op.drop_column("boss_position_windows", "offset_y_pct")
    op.drop_column("boss_position_windows", "offset_x_pct")
    op.drop_column("boss_position_windows", "zoom")
    op.drop_column("boss_position_windows", "map_image_height")
    op.drop_column("boss_position_windows", "map_image_width")
    op.add_column(
        "boss_position_windows",
        sa.Column("crop_x_pct", sa.Float(), nullable=False, server_default="0"),
    )
    op.add_column(
        "boss_position_windows",
        sa.Column("crop_y_pct", sa.Float(), nullable=False, server_default="0"),
    )
    op.add_column(
        "boss_position_windows",
        sa.Column("crop_width_pct", sa.Float(), nullable=False, server_default="100"),
    )
    op.add_column(
        "boss_position_windows",
        sa.Column("crop_height_pct", sa.Float(), nullable=False, server_default="100"),
    )
