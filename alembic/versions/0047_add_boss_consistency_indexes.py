"""add boss consistency indexes

Revision ID: 0047
Revises: 0046
Create Date: 2026-07-10
"""

import sqlalchemy as sa

from alembic import op

revision = "0047"
down_revision = "0046"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Covers the two queries behind /logs/bosses/<boss>/<difficulty> (web/routers/logs.py:
    # _boss_consistency_context), which filter on lower(boss_name)/difficulty and join on
    # report_id -- every match there already goes through func.lower(Fight.boss_name), so a
    # functional index on lower(boss_name) is used transparently with no query changes.
    op.create_index(
        "ix_fights_boss_name_lower_difficulty_report_id",
        "fights",
        [sa.text("lower(boss_name)"), "difficulty", "report_id"],
    )
    # Covers the same view's night-lookup query, which filters on ignored and orders by
    # start_time desc.
    op.create_index(
        "ix_warcraftlogs_reports_ignored_start_time",
        "warcraftlogs_reports",
        ["ignored", "start_time"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_warcraftlogs_reports_ignored_start_time",
        table_name="warcraftlogs_reports",
    )
    op.drop_index("ix_fights_boss_name_lower_difficulty_report_id", table_name="fights")
