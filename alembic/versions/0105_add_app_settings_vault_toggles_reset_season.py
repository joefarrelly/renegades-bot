"""add app_settings.vault_toggles_reset_season_id

Revision ID: 0105
Revises: 0104
Create Date: 2026-08-09
"""

import sqlalchemy as sa
from alembic import op

revision = "0105"
down_revision = "0104"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "app_settings",
        sa.Column("vault_toggles_reset_season_id", sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        "fk_app_settings_vault_toggles_reset_season_id",
        "app_settings",
        "seasons",
        ["vault_toggles_reset_season_id"],
        ["id"],
    )
    # Backfill to the newest known Season rather than leaving it null, so upgrading doesn't
    # itself trigger an immediate reset of whatever officers already had toggled -- the reset
    # only fires the first time the *current* season differs from this stored value.
    op.execute(
        """
        UPDATE app_settings
        SET vault_toggles_reset_season_id = (SELECT id FROM seasons ORDER BY id DESC LIMIT 1)
        """
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_app_settings_vault_toggles_reset_season_id",
        "app_settings",
        type_="foreignkey",
    )
    op.drop_column("app_settings", "vault_toggles_reset_season_id")
