"""add tracked_abilities, migrate logs_consumables, seed hardcoded class cooldowns

Revision ID: 0026
Revises: 0025
Create Date: 2026-07-03
"""

import sqlalchemy as sa

from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None

# The previously-hardcoded CLASS_COOLDOWNS from bot/wcl_cooldowns.py, seeded as the initial
# rows of tracked_abilities so existing behavior is unchanged after the table takes over.
_CLASS_COOLDOWNS: list[tuple[str, str, str, int]] = [
    ("Death Knight", "Icebound Fortitude", "defensive", 180),
    ("Death Knight", "Anti-Magic Shell", "defensive", 60),
    ("Death Knight", "Anti-Magic Zone", "raid", 180),
    ("Death Knight", "Vampiric Blood", "defensive", 90),
    ("Demon Hunter", "Blur", "defensive", 60),
    ("Demon Hunter", "Darkness", "raid", 180),
    ("Demon Hunter", "Netherwalk", "defensive", 180),
    ("Druid", "Barkskin", "defensive", 60),
    ("Druid", "Survival Instincts", "defensive", 180),
    ("Druid", "Ironbark", "external", 60),
    ("Druid", "Tranquility", "raid", 180),
    ("Evoker", "Obsidian Scales", "defensive", 90),
    ("Evoker", "Renewing Blaze", "defensive", 90),
    ("Evoker", "Rewind", "raid", 180),
    ("Evoker", "Time Dilation", "external", 30),
    ("Hunter", "Aspect of the Turtle", "defensive", 180),
    ("Hunter", "Exhilaration", "defensive", 120),
    ("Mage", "Ice Block", "defensive", 240),
    ("Mage", "Mass Barrier", "raid", 180),
    ("Mage", "Alter Time", "defensive", 60),
    ("Monk", "Fortifying Brew", "defensive", 180),
    ("Monk", "Life Cocoon", "external", 120),
    ("Monk", "Diffuse Magic", "defensive", 90),
    ("Monk", "Revival", "raid", 180),
    ("Paladin", "Divine Shield", "defensive", 300),
    ("Paladin", "Blessing of Protection", "external", 300),
    ("Paladin", "Blessing of Sacrifice", "external", 120),
    ("Paladin", "Aura Mastery", "raid", 180),
    ("Paladin", "Ardent Defender", "defensive", 120),
    ("Paladin", "Guardian of Ancient Kings", "defensive", 300),
    ("Priest", "Pain Suppression", "external", 180),
    ("Priest", "Guardian Spirit", "external", 180),
    ("Priest", "Divine Hymn", "raid", 180),
    ("Priest", "Fade", "defensive", 30),
    ("Priest", "Desperate Prayer", "defensive", 90),
    ("Rogue", "Cloak of Shadows", "defensive", 120),
    ("Rogue", "Feint", "defensive", 15),
    ("Rogue", "Crimson Vial", "defensive", 15),
    ("Shaman", "Astral Shift", "defensive", 90),
    ("Shaman", "Spirit Link Totem", "raid", 180),
    ("Shaman", "Healing Tide Totem", "raid", 180),
    ("Warlock", "Unending Resolve", "defensive", 180),
    ("Warlock", "Dark Pact", "defensive", 60),
    ("Warrior", "Shield Wall", "defensive", 240),
    ("Warrior", "Rallying Cry", "raid", 180),
    ("Warrior", "Last Stand", "defensive", 180),
    ("Warrior", "Spell Reflection", "defensive", 25),
]


def upgrade() -> None:
    op.create_table(
        "tracked_abilities",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("wow_class", sa.String(20), nullable=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("cooldown_seconds", sa.Integer(), nullable=True),
        sa.Column("ability_id", sa.Integer(), nullable=True),
        sa.Column("icon", sa.String(200), nullable=True),
        sa.UniqueConstraint("name", "wow_class"),
    )

    # Bring over existing officer-configured consumables (universal, wow_class stays NULL).
    op.execute(
        """
        INSERT INTO tracked_abilities (name, wow_class, kind, cooldown_seconds, ability_id, icon)
        SELECT name, NULL, kind, NULL, ability_id, icon FROM logs_consumables
        """
    )

    # Seed the previously-hardcoded class cooldowns.
    tracked_abilities = sa.table(
        "tracked_abilities",
        sa.column("name", sa.String),
        sa.column("wow_class", sa.String),
        sa.column("kind", sa.String),
        sa.column("cooldown_seconds", sa.Integer),
    )
    op.bulk_insert(
        tracked_abilities,
        [
            {
                "name": name,
                "wow_class": wow_class,
                "kind": kind,
                "cooldown_seconds": cooldown_seconds,
            }
            for wow_class, name, kind, cooldown_seconds in _CLASS_COOLDOWNS
        ],
    )

    # Backfill ability_id/icon for the newly-seeded cooldowns from casts already ingested,
    # same "global across every report" lookup reanalyze_all_fights already does for
    # consumables -- so a cooldown someone has already cast doesn't show blank until the next
    # nightly reanalyze.
    op.execute(
        """
        UPDATE tracked_abilities ta
        SET ability_id = found.ability_id, icon = found.icon
        FROM (
            SELECT DISTINCT ON (elem->>'ability_name')
                elem->>'ability_name' AS name,
                (elem->>'abilityGameID')::int AS ability_id,
                elem->>'ability_icon' AS icon
            FROM fight_raw_events, jsonb_array_elements(casts::jsonb) AS elem
            WHERE elem->>'ability_icon' IS NOT NULL
        ) found
        WHERE ta.name = found.name AND ta.icon IS NULL
        """
    )

    op.drop_table("logs_consumables")
    op.drop_table("ability_icons")


def downgrade() -> None:
    op.create_table(
        "logs_consumables",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("ability_id", sa.Integer(), nullable=True),
        sa.Column("icon", sa.String(200), nullable=True),
    )
    op.execute(
        """
        INSERT INTO logs_consumables (name, kind, ability_id, icon)
        SELECT name, kind, ability_id, icon FROM tracked_abilities WHERE wow_class IS NULL
        """
    )
    op.create_table(
        "ability_icons",
        sa.Column("name", sa.String(100), primary_key=True),
        sa.Column("ability_id", sa.Integer(), nullable=True),
        sa.Column("icon", sa.String(200), nullable=True),
    )
    op.drop_table("tracked_abilities")
