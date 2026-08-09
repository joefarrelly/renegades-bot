"""add cast_ability_names

Revision ID: 0110
Revises: 0109
Create Date: 2026-08-09
"""

import sqlalchemy as sa
from alembic import op

revision = "0110"
down_revision = "0109"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cast_ability_names",
        sa.Column("name", sa.String(length=255), primary_key=True),
        sa.Column("ability_id", sa.Integer(), nullable=True),
        sa.Column("icon", sa.String(length=255), nullable=True),
    )
    # One-time backfill from every already-ingested fight's raw Casts events. Going forward,
    # bot/cogs/logs.py upserts new distinct names at ingest time instead of re-scanning history.
    op.execute(
        """
        INSERT INTO cast_ability_names (name, ability_id, icon)
        SELECT DISTINCT ON (elem->>'ability_name')
            elem->>'ability_name' AS name,
            (elem->>'abilityGameID')::int AS ability_id,
            elem->>'ability_icon' AS icon
        FROM fight_raw_events, jsonb_array_elements(casts::jsonb) AS elem
        WHERE elem->>'ability_name' IS NOT NULL
        ON CONFLICT (name) DO NOTHING
        """
    )


def downgrade() -> None:
    op.drop_table("cast_ability_names")
