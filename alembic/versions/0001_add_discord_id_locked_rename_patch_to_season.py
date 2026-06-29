"""add discord_id_locked to raiders, rename patch to season on tiers

Revision ID: 0001
Revises:
Create Date: 2026-06-29

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: Union[str, None] = "0000"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "raiders",
        sa.Column(
            "discord_id_locked", sa.Boolean(), nullable=False, server_default="false"
        ),
    )
    op.alter_column("tiers", "patch", new_column_name="season")


def downgrade() -> None:
    op.alter_column("tiers", "season", new_column_name="patch")
    op.drop_column("raiders", "discord_id_locked")
