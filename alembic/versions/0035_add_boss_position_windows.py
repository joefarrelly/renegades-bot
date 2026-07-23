"""add boss_position_windows and fight_position_captures

Revision ID: 0035
Revises: 0034
Create Date: 2026-07-04
"""

import sqlalchemy as sa

from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "boss_position_windows",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("boss_id", sa.Integer(), sa.ForeignKey("bosses.id"), nullable=False),
        sa.Column("label", sa.String(100), nullable=False),
        sa.Column("start_phase_id", sa.Integer(), nullable=False),
        sa.Column("start_offset_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("end_phase_id", sa.Integer(), nullable=False),
        sa.Column("end_offset_ms", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_table(
        "fight_position_captures",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("fight_id", sa.Integer(), sa.ForeignKey("fights.id"), nullable=False),
        sa.Column(
            "window_id",
            sa.Integer(),
            sa.ForeignKey("boss_position_windows.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("start_ms", sa.Integer(), nullable=False),
        sa.Column("end_ms", sa.Integer(), nullable=False),
        sa.Column("bounding_box", sa.JSON(), nullable=False),
        sa.Column("samples", sa.JSON(), nullable=False),
        sa.UniqueConstraint("fight_id", "window_id"),
    )


def downgrade() -> None:
    op.drop_table("fight_position_captures")
    op.drop_table("boss_position_windows")
