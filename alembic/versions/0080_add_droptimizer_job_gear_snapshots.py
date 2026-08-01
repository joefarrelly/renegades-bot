"""add droptimizer_job_gear_snapshots

Revision ID: 0080
Revises: 0079
Create Date: 2026-08-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0080"
down_revision = "0079"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "droptimizer_job_gear_snapshots",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "raider_id",
            sa.Integer(),
            sa.ForeignKey("raiders.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("job_key", sa.String(length=50), nullable=False),
        sa.Column("gear_signature", sa.JSON(), nullable=False),
        sa.Column("simmed_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("raider_id", "job_key"),
    )


def downgrade() -> None:
    op.drop_table("droptimizer_job_gear_snapshots")
