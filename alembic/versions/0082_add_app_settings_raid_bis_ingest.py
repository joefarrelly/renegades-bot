"""add app_settings.raid_bis_ingest_enabled

Revision ID: 0082
Revises: 0081
Create Date: 2026-08-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0082"
down_revision = "0081"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "app_settings",
        sa.Column(
            "raid_bis_ingest_enabled",
            sa.Boolean(),
            nullable=False,
            server_default="true",
        ),
    )


def downgrade() -> None:
    op.drop_column("app_settings", "raid_bis_ingest_enabled")
