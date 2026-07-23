"""add warcraftlogs_reports and fights tables

Revision ID: 0015
Revises: 0014
Create Date: 2026-07-01
"""

import sqlalchemy as sa

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "warcraftlogs_reports",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("report_code", sa.String(20), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("zone_name", sa.String(100), nullable=True),
        sa.Column("start_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("imported_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("report_code"),
    )
    op.create_table(
        "fights",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("report_id", sa.Integer(), nullable=False),
        sa.Column("wcl_fight_id", sa.Integer(), nullable=False),
        sa.Column("boss_name", sa.String(100), nullable=False),
        sa.Column("difficulty", sa.String(20), nullable=False),
        sa.Column("pull_number", sa.Integer(), nullable=False),
        sa.Column("kill", sa.Boolean(), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("analysis", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["report_id"], ["warcraftlogs_reports.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("report_id", "wcl_fight_id"),
    )


def downgrade() -> None:
    op.drop_table("fights")
    op.drop_table("warcraftlogs_reports")
