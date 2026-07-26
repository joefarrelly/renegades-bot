"""add simc_default_profiles

Revision ID: 0058
Revises: 0057
Create Date: 2026-07-26
"""

import sqlalchemy as sa
from alembic import op

revision = "0058"
down_revision = "0057"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "simc_default_profiles",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("filename", sa.String(100), nullable=False),
        sa.Column("label", sa.String(100), nullable=False),
        sa.Column("raw_text", sa.Text(), nullable=False),
        sa.Column("source_url", sa.String(300), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("filename"),
    )


def downgrade() -> None:
    op.drop_table("simc_default_profiles")
