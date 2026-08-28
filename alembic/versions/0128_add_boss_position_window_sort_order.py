"""add boss_position_windows.sort_order

Revision ID: 0128
Revises: 0127
Create Date: 2026-08-28
"""

import sqlalchemy as sa
from alembic import op

revision = "0128"
down_revision = "0127"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "boss_position_windows",
        sa.Column(
            "sort_order",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    # Seed each boss's existing windows in their current phase order so the first render after
    # this migration matches what officers saw before (they can then drag to change it).
    op.execute(
        """
        UPDATE boss_position_windows AS w
        SET sort_order = ranked.rn
        FROM (
            SELECT id,
                   ROW_NUMBER() OVER (
                       PARTITION BY boss_id
                       ORDER BY start_phase_id, start_offset_ms, id
                   ) - 1 AS rn
            FROM boss_position_windows
        ) AS ranked
        WHERE w.id = ranked.id
        """
    )


def downgrade() -> None:
    op.drop_column("boss_position_windows", "sort_order")
