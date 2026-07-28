"""add droptimizer_sims.raid_instance_id

Revision ID: 0068
Revises: 0067
Create Date: 2026-07-28
"""

import sqlalchemy as sa
from alembic import op

revision = "0068"
down_revision = "0067"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "droptimizer_sims",
        sa.Column("raid_instance_id", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("droptimizer_sims", "raid_instance_id")
