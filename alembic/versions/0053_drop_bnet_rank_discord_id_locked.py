"""drop raiders.bnet_rank and raiders.discord_id_locked

Revision ID: 0053
Revises: 0052
Create Date: 2026-07-11
"""

import sqlalchemy as sa

from alembic import op

revision = "0053"
down_revision = "0052"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("raiders", "bnet_rank")
    op.drop_column("raiders", "discord_id_locked")


def downgrade() -> None:
    op.add_column(
        "raiders",
        sa.Column(
            "discord_id_locked", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    op.add_column(
        "raiders",
        sa.Column("bnet_rank", sa.Integer(), nullable=False, server_default="9"),
    )
