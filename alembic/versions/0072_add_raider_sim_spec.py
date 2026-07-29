"""add raiders.sim_spec

Revision ID: 0072
Revises: 0071
Create Date: 2026-07-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0072"
down_revision = "0071"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("raiders", sa.Column("sim_spec", sa.String(30), nullable=True))


def downgrade() -> None:
    op.drop_column("raiders", "sim_spec")
