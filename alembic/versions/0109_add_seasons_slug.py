"""add seasons.slug

Revision ID: 0109
Revises: 0108
Create Date: 2026-08-09
"""

import sqlalchemy as sa
from alembic import op

revision = "0109"
down_revision = "0108"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("seasons", sa.Column("slug", sa.String(length=100), nullable=True))
    # Same slugify convention as Expansion.slug/Tier.slug: lowercase, spaces to hyphens,
    # apostrophes stripped.
    op.execute(
        """
        UPDATE seasons
        SET slug = lower(replace(replace(name, ' ', '-'), '''', ''))
        """
    )
    op.alter_column("seasons", "slug", nullable=False)
    op.create_unique_constraint(
        "uq_seasons_expansion_id_slug", "seasons", ["expansion_id", "slug"]
    )


def downgrade() -> None:
    op.drop_constraint("uq_seasons_expansion_id_slug", "seasons", type_="unique")
    op.drop_column("seasons", "slug")
