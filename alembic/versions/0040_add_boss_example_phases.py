"""add cached example_phases to bosses

Revision ID: 0040
Revises: 0039
Create Date: 2026-07-05
"""

import sqlalchemy as sa

from alembic import op

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("bosses", sa.Column("example_phases", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("bosses", "example_phases")
