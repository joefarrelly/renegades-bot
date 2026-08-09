"""add app_settings.raids_import_enabled

Revision ID: 0101
Revises: 0100
Create Date: 2026-08-09
"""

import sqlalchemy as sa
from alembic import op

revision = "0101"
down_revision = "0100"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "app_settings",
        sa.Column(
            "raids_import_enabled",
            sa.Boolean(),
            nullable=False,
            server_default="true",
        ),
    )


def downgrade() -> None:
    op.drop_column("app_settings", "raids_import_enabled")
