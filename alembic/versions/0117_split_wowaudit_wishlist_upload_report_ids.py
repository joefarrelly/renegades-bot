"""split wowaudit_wishlist_uploads.report_id into heroic_report_id/mythic_report_id

Revision ID: 0117
Revises: 0116
Create Date: 2026-08-18
"""

import sqlalchemy as sa
from alembic import op

revision = "0117"
down_revision = "0116"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "wowaudit_wishlist_uploads",
        sa.Column("heroic_report_id", sa.String(length=30), nullable=True),
    )
    op.add_column(
        "wowaudit_wishlist_uploads",
        sa.Column("mythic_report_id", sa.String(length=30), nullable=True),
    )
    op.execute(
        """
        UPDATE wowaudit_wishlist_uploads
        SET heroic_report_id = CASE WHEN difficulty = 'heroic' THEN report_id END,
            mythic_report_id = CASE WHEN difficulty = 'mythic' THEN report_id END
        """
    )
    op.drop_column("wowaudit_wishlist_uploads", "difficulty")
    op.drop_column("wowaudit_wishlist_uploads", "report_id")


def downgrade() -> None:
    op.add_column(
        "wowaudit_wishlist_uploads",
        sa.Column("report_id", sa.String(length=30), nullable=True),
    )
    op.add_column(
        "wowaudit_wishlist_uploads",
        sa.Column("difficulty", sa.String(length=10), nullable=True),
    )
    op.execute(
        """
        UPDATE wowaudit_wishlist_uploads
        SET report_id = COALESCE(mythic_report_id, heroic_report_id),
            difficulty = CASE WHEN mythic_report_id IS NOT NULL THEN 'mythic' ELSE 'heroic' END
        """
    )
    op.alter_column("wowaudit_wishlist_uploads", "report_id", nullable=False)
    op.alter_column("wowaudit_wishlist_uploads", "difficulty", nullable=False)
    op.drop_column("wowaudit_wishlist_uploads", "mythic_report_id")
    op.drop_column("wowaudit_wishlist_uploads", "heroic_report_id")
