"""add droptimizer_sims.track

Revision ID: 0061
Revises: 0060
Create Date: 2026-07-26
"""

import sqlalchemy as sa
from alembic import op

revision = "0061"
down_revision = "0060"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "droptimizer_sims",
        sa.Column("track", sa.String(50), nullable=False, server_default=""),
    )
    op.alter_column("droptimizer_sims", "track", server_default=None)


def downgrade() -> None:
    op.drop_column("droptimizer_sims", "track")
