"""add app_settings.vault_crest_reminder_message

Revision ID: 0130
Revises: 0129
Create Date: 2026-09-22
"""

import sqlalchemy as sa
from alembic import op

revision = "0130"
down_revision = "0129"
branch_labels = None
depends_on = None

_CREST_MESSAGE = "You're missing {myth_missing} Myth Track crests this week."


def upgrade() -> None:
    op.add_column(
        "app_settings",
        sa.Column(
            "vault_crest_reminder_message",
            sa.String(500),
            nullable=False,
            server_default=_CREST_MESSAGE,
        ),
    )


def downgrade() -> None:
    op.drop_column("app_settings", "vault_crest_reminder_message")
