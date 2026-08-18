"""add app_settings.wowaudit_auto_upload_enabled and sim_automation_enabled

Revision ID: 0118
Revises: 0117
Create Date: 2026-08-18
"""

import sqlalchemy as sa
from alembic import op

revision = "0118"
down_revision = "0117"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "app_settings",
        sa.Column(
            "wowaudit_auto_upload_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )
    op.add_column(
        "app_settings",
        sa.Column(
            "sim_automation_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )


def downgrade() -> None:
    op.drop_column("app_settings", "sim_automation_enabled")
    op.drop_column("app_settings", "wowaudit_auto_upload_enabled")
