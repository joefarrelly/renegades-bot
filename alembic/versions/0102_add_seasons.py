"""add seasons table, backfill one row per existing (expansion, Tier.season)

Revision ID: 0102
Revises: 0101
Create Date: 2026-08-09
"""

import sqlalchemy as sa
from alembic import op

revision = "0102"
down_revision = "0101"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "seasons",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "expansion_id",
            sa.Integer(),
            sa.ForeignKey("expansions.id"),
            nullable=False,
        ),
        sa.Column("name", sa.String(50), nullable=False),
        sa.Column("preseason_start_date", sa.Date(), nullable=True),
        sa.Column("season_start_date", sa.Date(), nullable=True),
        sa.Column("end_date", sa.Date(), nullable=True),
        sa.UniqueConstraint("expansion_id", "name"),
    )

    # Every distinct (expansion, season) already in use gets a bare row (no dates), so
    # current_season_name() has an undated baseline season to fall back to rather than every
    # existing season string resolving to nothing.
    connection = op.get_bind()
    tiers = sa.table(
        "tiers",
        sa.column("expansion_id", sa.Integer()),
        sa.column("season", sa.String()),
    )
    seasons = sa.table(
        "seasons",
        sa.column("expansion_id", sa.Integer()),
        sa.column("name", sa.String()),
    )
    existing = connection.execute(
        sa.select(tiers.c.expansion_id, tiers.c.season)
        .distinct()
        .where(tiers.c.season.isnot(None))
    ).fetchall()
    for row in existing:
        connection.execute(
            seasons.insert().values(expansion_id=row.expansion_id, name=row.season)
        )


def downgrade() -> None:
    op.drop_table("seasons")
