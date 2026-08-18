"""add wowaudit_wishlist_uploads and app_settings.wowaudit_wishlist_preserve_days

Revision ID: 0116
Revises: 0115
Create Date: 2026-08-18
"""

import sqlalchemy as sa
from alembic import op

revision = "0116"
down_revision = "0115"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "app_settings",
        sa.Column(
            "wowaudit_wishlist_preserve_days",
            sa.Integer(),
            nullable=False,
            server_default="7",
        ),
    )
    op.create_table(
        "wowaudit_wishlist_uploads",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "raider_id",
            sa.Integer(),
            sa.ForeignKey("raiders.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("difficulty", sa.String(length=10), nullable=False),
        sa.Column("report_id", sa.String(length=30), nullable=False),
        sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("wowaudit_wishlist_uploads")
    op.drop_column("app_settings", "wowaudit_wishlist_preserve_days")
