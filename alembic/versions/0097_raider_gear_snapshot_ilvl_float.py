"""raider_gear_snapshots.equipped_item_level to float

Revision ID: 0097
Revises: 0096
Create Date: 2026-08-09
"""

import sqlalchemy as sa
from alembic import op

revision = "0097"
down_revision = "0096"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "raider_gear_snapshots",
        "equipped_item_level",
        type_=sa.Float(),
        existing_type=sa.Integer(),
    )


def downgrade() -> None:
    op.alter_column(
        "raider_gear_snapshots",
        "equipped_item_level",
        type_=sa.Integer(),
        existing_type=sa.Float(),
    )
