"""add boss_id to required_buff_groups

Revision ID: 0098
Revises: 0097
Create Date: 2026-08-09
"""

import sqlalchemy as sa
from alembic import op

revision = "0098"
down_revision = "0097"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "required_buff_groups",
        sa.Column(
            "boss_id",
            sa.Integer(),
            sa.ForeignKey("bosses.id"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("required_buff_groups", "boss_id")
