"""add app_settings vault reminder config (slots required, editable messages)

Revision ID: 0112
Revises: 0111
Create Date: 2026-08-11
"""

import sqlalchemy as sa
from alembic import op

revision = "0112"
down_revision = "0111"
branch_labels = None
depends_on = None

_MPLUS_MESSAGE = (
    "Just a friendly reminder: you don't currently have all "
    "{mplus_slots_required} Mythic+ vault slots filled at a +10 or higher this week "
    "({mplus_done}/{mplus_required} qualifying runs)."
)
_OPTIONS_MESSAGE = (
    "Just a friendly reminder: you don't currently have "
    "{options_target} vault options this week."
)


def upgrade() -> None:
    op.add_column(
        "app_settings",
        sa.Column(
            "vault_mplus_slots_required",
            sa.Integer(),
            nullable=False,
            server_default="3",
        ),
    )
    op.add_column(
        "app_settings",
        sa.Column(
            "vault_mplus_reminder_message",
            sa.String(500),
            nullable=False,
            server_default=_MPLUS_MESSAGE,
        ),
    )
    op.add_column(
        "app_settings",
        sa.Column(
            "vault_options_reminder_message",
            sa.String(500),
            nullable=False,
            server_default=_OPTIONS_MESSAGE,
        ),
    )


def downgrade() -> None:
    op.drop_column("app_settings", "vault_options_reminder_message")
    op.drop_column("app_settings", "vault_mplus_reminder_message")
    op.drop_column("app_settings", "vault_mplus_slots_required")
