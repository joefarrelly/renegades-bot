"""add map image crop box to boss_position_windows

Revision ID: 0037
Revises: 0036
Create Date: 2026-07-04
"""

import sqlalchemy as sa

from alembic import op

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None


def upgrade() -> None:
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


def downgrade() -> None:
    op.drop_column("boss_position_windows", "crop_height_pct")
    op.drop_column("boss_position_windows", "crop_width_pct")
    op.drop_column("boss_position_windows", "crop_y_pct")
    op.drop_column("boss_position_windows", "crop_x_pct")
