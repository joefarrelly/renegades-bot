"""add boss_avoidable_abilities

Revision ID: 0028
Revises: 0027
Create Date: 2026-07-03
"""

import sqlalchemy as sa

from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "boss_avoidable_abilities",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("boss_id", sa.Integer(), sa.ForeignKey("bosses.id"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("ability_id", sa.Integer(), nullable=True),
        sa.Column("icon", sa.String(200), nullable=True),
        sa.UniqueConstraint("boss_id", "name"),
    )


def downgrade() -> None:
    op.drop_table("boss_avoidable_abilities")
