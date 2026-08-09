"""convert tier/weekly_vault/raider_gear_snapshot/season_survey/boe_item season strings to FKs

Revision ID: 0104
Revises: 0103
Create Date: 2026-08-09
"""

import sqlalchemy as sa
from alembic import op

revision = "0104"
down_revision = "0103"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "tiers",
        sa.Column(
            "season_id", sa.Integer(), sa.ForeignKey("seasons.id"), nullable=True
        ),
    )
    op.add_column(
        "weekly_vaults",
        sa.Column(
            "season_id", sa.Integer(), sa.ForeignKey("seasons.id"), nullable=True
        ),
    )
    op.add_column(
        "raider_gear_snapshots",
        sa.Column(
            "season_id", sa.Integer(), sa.ForeignKey("seasons.id"), nullable=True
        ),
    )
    op.add_column(
        "season_surveys",
        sa.Column(
            "season_id", sa.Integer(), sa.ForeignKey("seasons.id"), nullable=True
        ),
    )
    op.add_column(
        "boe_items",
        sa.Column(
            "season_id", sa.Integer(), sa.ForeignKey("seasons.id"), nullable=True
        ),
    )

    connection = op.get_bind()
    seasons = sa.table(
        "seasons",
        sa.column("id", sa.Integer()),
        sa.column("expansion_id", sa.Integer()),
        sa.column("name", sa.String()),
    )

    # Tier: unambiguous, matched by (expansion_id, season) directly.
    tiers = sa.table(
        "tiers",
        sa.column("id", sa.Integer()),
        sa.column("expansion_id", sa.Integer()),
        sa.column("season", sa.String()),
        sa.column("season_id", sa.Integer()),
    )
    for row in connection.execute(
        sa.select(tiers.c.id, tiers.c.expansion_id, tiers.c.season)
    ).fetchall():
        season_id = connection.execute(
            sa.select(seasons.c.id).where(
                seasons.c.expansion_id == row.expansion_id, seasons.c.name == row.season
            )
        ).scalar()
        connection.execute(
            tiers.update().where(tiers.c.id == row.id).values(season_id=season_id)
        )

    # WeeklyVault/RaiderGearSnapshot/SeasonSurvey/BoeItem: no expansion context on these rows, so
    # matched by name alone -- unambiguous today (one expansion, one Season row exists), and if a
    # name were ever to match more than one Season row, the newest (highest id) wins rather than
    # erroring, same "prefer newest" tie-break used elsewhere in this app.
    for table_name in (
        "weekly_vaults",
        "raider_gear_snapshots",
        "season_surveys",
        "boe_items",
    ):
        table = sa.table(
            table_name,
            sa.column("id", sa.Integer()),
            sa.column("season", sa.String()),
            sa.column("season_id", sa.Integer()),
        )
        rows = connection.execute(
            sa.select(table.c.id, table.c.season).where(table.c.season.isnot(None))
        ).fetchall()
        for row in rows:
            season_id = connection.execute(
                sa.select(seasons.c.id)
                .where(seasons.c.name == row.season)
                .order_by(seasons.c.id.desc())
                .limit(1)
            ).scalar()
            connection.execute(
                table.update().where(table.c.id == row.id).values(season_id=season_id)
            )

    op.alter_column("tiers", "season_id", nullable=False)

    op.drop_column("tiers", "season")
    op.drop_column("weekly_vaults", "season")
    op.drop_column("raider_gear_snapshots", "season")
    op.drop_column("season_surveys", "season")
    op.drop_column("boe_items", "season")


def downgrade() -> None:
    op.add_column("tiers", sa.Column("season", sa.String(20), nullable=True))
    op.add_column("weekly_vaults", sa.Column("season", sa.String(20), nullable=True))
    op.add_column(
        "raider_gear_snapshots", sa.Column("season", sa.String(20), nullable=True)
    )
    op.add_column("season_surveys", sa.Column("season", sa.String(50), nullable=True))
    op.add_column("boe_items", sa.Column("season", sa.String(50), nullable=True))

    connection = op.get_bind()
    seasons = sa.table(
        "seasons", sa.column("id", sa.Integer()), sa.column("name", sa.String())
    )
    for table_name in (
        "tiers",
        "weekly_vaults",
        "raider_gear_snapshots",
        "season_surveys",
        "boe_items",
    ):
        table = sa.table(
            table_name,
            sa.column("id", sa.Integer()),
            sa.column("season", sa.String()),
            sa.column("season_id", sa.Integer()),
        )
        rows = connection.execute(
            sa.select(table.c.id, table.c.season_id).where(
                table.c.season_id.isnot(None)
            )
        ).fetchall()
        for row in rows:
            name = connection.execute(
                sa.select(seasons.c.name).where(seasons.c.id == row.season_id)
            ).scalar()
            connection.execute(
                table.update().where(table.c.id == row.id).values(season=name)
            )

    op.alter_column("tiers", "season", nullable=False)

    op.drop_column("tiers", "season_id")
    op.drop_column("weekly_vaults", "season_id")
    op.drop_column("raider_gear_snapshots", "season_id")
    op.drop_column("season_surveys", "season_id")
    op.drop_column("boe_items", "season_id")
