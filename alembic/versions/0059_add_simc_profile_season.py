"""add simc_default_profiles.season

Revision ID: 0059
Revises: 0058
Create Date: 2026-07-26
"""

import sqlalchemy as sa
from alembic import op

revision = "0059"
down_revision = "0058"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "simc_default_profiles",
        sa.Column("season", sa.String(20), nullable=False, server_default=""),
    )
    op.alter_column("simc_default_profiles", "season", server_default=None)


def downgrade() -> None:
    op.drop_column("simc_default_profiles", "season")
