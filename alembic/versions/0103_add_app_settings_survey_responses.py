"""add app_settings.survey_responses_enabled

Revision ID: 0103
Revises: 0102
Create Date: 2026-08-09
"""

import sqlalchemy as sa
from alembic import op

revision = "0103"
down_revision = "0102"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "app_settings",
        sa.Column(
            "survey_responses_enabled",
            sa.Boolean(),
            nullable=False,
            server_default="true",
        ),
    )


def downgrade() -> None:
    op.drop_column("app_settings", "survey_responses_enabled")
