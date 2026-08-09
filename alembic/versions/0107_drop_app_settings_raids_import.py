"""drop app_settings.raids_import_enabled

Revision ID: 0107
Revises: 0106
Create Date: 2026-08-09
"""

import sqlalchemy as sa
from alembic import op

revision = "0107"
down_revision = "0106"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("app_settings", "raids_import_enabled")


def downgrade() -> None:
    op.add_column(
        "app_settings",
        sa.Column(
            "raids_import_enabled",
            sa.Boolean(),
            nullable=False,
            server_default="true",
        ),
    )
