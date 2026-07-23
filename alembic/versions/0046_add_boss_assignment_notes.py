"""add boss_assignment_notes

Revision ID: 0046
Revises: 0045
Create Date: 2026-07-09
"""

import sqlalchemy as sa

from alembic import op

revision = "0046"
down_revision = "0045"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "boss_assignment_notes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("boss_id", sa.Integer(), sa.ForeignKey("bosses.id"), nullable=False),
        sa.Column("difficulty", sa.String(20), nullable=False),
        sa.Column("raw_text", sa.Text(), nullable=False),
        sa.Column("assignments", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("boss_id", "difficulty"),
    )


def downgrade() -> None:
    op.drop_table("boss_assignment_notes")
