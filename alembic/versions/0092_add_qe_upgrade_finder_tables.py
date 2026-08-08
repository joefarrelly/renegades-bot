"""add qe upgrade finder tables

Revision ID: 0092
Revises: 0091
Create Date: 2026-08-08
"""

import sqlalchemy as sa
from alembic import op

revision = "0092"
down_revision = "0091"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "qe_upgrade_finder_sims",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "raider_id",
            sa.Integer(),
            sa.ForeignKey("raiders.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("character_name", sa.String(50), nullable=False),
        sa.Column("wow_class", sa.String(30), nullable=False),
        sa.Column("spec", sa.String(30), nullable=False),
        sa.Column("simmed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("imported_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("uf_settings", sa.JSON(), nullable=False),
        sa.Column("results", sa.JSON(), nullable=False),
    )

    op.create_table(
        "qe_upgrade_finder_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("current_raider_name", sa.String(50), nullable=True),
        sa.Column("total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("completed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("skipped", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("results", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("pending", sa.JSON(), nullable=False, server_default="[]"),
    )

    op.create_table(
        "qe_gear_snapshots",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "raider_id",
            sa.Integer(),
            sa.ForeignKey("raiders.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("gear_signature", sa.JSON(), nullable=False),
        sa.Column("simmed_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("qe_gear_snapshots")
    op.drop_table("qe_upgrade_finder_runs")
    op.drop_table("qe_upgrade_finder_sims")
