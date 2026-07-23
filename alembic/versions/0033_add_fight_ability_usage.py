"""add fight_ability_usage

Revision ID: 0033
Revises: 0032
Create Date: 2026-07-03
"""

import sqlalchemy as sa

from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "fight_ability_usage",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "fight_id",
            sa.Integer(),
            sa.ForeignKey("fights.id"),
            nullable=False,
            unique=True,
        ),
        sa.Column("usage", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("fight_ability_usage")
