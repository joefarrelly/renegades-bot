"""DB-backed access to shared.models.TrackedAbility -- the officer-managed registry of every
class defensive/external/raid cooldown and universal healthstone/healing/combat potion tracked
in Warcraft Logs pull analysis (replaces what used to be the hardcoded CLASS_COOLDOWNS dict).

Matched by ability name against WCL cast events rather than spell ID, since ability names are
stable across talent/scaling changes and WCL already resolves them for us.
"""

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.wcl_analysis import spaced_class_name
from shared.models import AbilityCooldownExport, FightRawEvents, TrackedAbility

# Matches a `["Ability Name"] = 180,` entry from a WoW addon SavedVariables file -- see
# parse_cooldown_export() for the exact table shape this expects.
_COOLDOWN_EXPORT_ENTRY = re.compile(r'\["([^"]+)"\]\s*=\s*(\d+)')

# TrackedAbility kinds shown on the per-boss consistency view (web/routers/logs.py) --
# interrupt/dispel are excluded since they're situational/fight-dependent rather than
# "press on cooldown" abilities.
CONSISTENCY_KINDS = (
    "defensive",
    "external",
    "raid",
    "healing",
    "dps",
    "healthstone",
    "healing_potion",
    "combat_potion",
)

WOW_CLASSES = [
    "Death Knight",
    "Demon Hunter",
    "Druid",
    "Evoker",
    "Hunter",
    "Mage",
    "Monk",
    "Paladin",
    "Priest",
    "Rogue",
    "Shaman",
    "Warlock",
    "Warrior",
]


async def load_tracked_abilities(session: AsyncSession) -> list[dict[str, Any]]:
    rows = await session.scalars(select(TrackedAbility))
    return [
        {
            "name": r.name,
            "wow_class": r.wow_class,
            "kind": r.kind,
            "cooldown_seconds": r.cooldown_seconds,
            "ability_id": r.ability_id,
            "icon": r.icon,
        }
        for r in rows
    ]


def defensive_buff_names(tracked_abilities: list[dict[str, Any]]) -> set[str]:
    """Personal defensive/external buffs worth checking "was this active at time of death" --
    excludes "raid" kind cooldowns, which are raid-wide and less meaningful per-death.
    """
    return {
        a["name"] for a in tracked_abilities if a["kind"] in ("defensive", "external")
    }


def defensive_buffs_filter_expression(tracked_abilities: list[dict[str, Any]]) -> str:
    """WCL filterExpression scoping a Buffs query to just defensive_buff_names.

    A full report's Buffs event volume is enormous (1M+ events for a raid night) since it
    covers every buff/debuff on every player; this keeps the query to a few dozen events.
    """
    names = ", ".join(
        f'"{name}"' for name in sorted(defensive_buff_names(tracked_abilities))
    )
    return f"ability.name in ({names})"


def parse_cooldown_export(text: str) -> dict[str, int]:
    """Parses ability-name -> base-cooldown-seconds pairs out of a WoW addon SavedVariables
    file, for the /setup/ Logs tab's cooldown import.

    Expects a saved global table shaped like:
        RenegadesCooldownExportDB = {
            ["Icebound Fortitude"] = 180,
            ["Vampiric Blood"] = 90,
        }
    Extracted with a regex rather than a real Lua parser -- SavedVariables files are Lua source
    in general, but this only ever needs to read a flat string-to-number table our own addon
    wrote, so a small, dependency-free pattern match is enough and can't execute arbitrary code
    from an uploaded file.
    """
    return {
        name: int(seconds) for name, seconds in _COOLDOWN_EXPORT_ENTRY.findall(text)
    }


async def store_cooldown_export(
    session: AsyncSession, cooldowns_by_name: dict[str, int]
) -> None:
    """Upserts every name/cooldown pair from an addon export into AbilityCooldownExport,
    independent of which abilities are currently tracked, so the data is available to auto-fill
    a TrackedAbility's cooldown_seconds whenever one is added later (see
    lookup_exported_cooldown) without needing the export re-uploaded.
    """
    existing = {
        row.name: row
        for row in await session.scalars(select(AbilityCooldownExport))
        if row.name in cooldowns_by_name
    }
    for name, seconds in cooldowns_by_name.items():
        row = existing.get(name)
        if row:
            row.cooldown_seconds = seconds
        else:
            session.add(AbilityCooldownExport(name=name, cooldown_seconds=seconds))


async def lookup_exported_cooldown(session: AsyncSession, name: str) -> int | None:
    """The most recently uploaded addon export's cooldown for `name`, if any -- used to
    auto-fill cooldown_seconds when a new TrackedAbility is added without one typed in.
    """
    return await session.scalar(
        select(AbilityCooldownExport.cooldown_seconds).where(
            AbilityCooldownExport.name == name
        )
    )


async def browse_class_casts(
    session: AsyncSession, wow_class: str, exclude_names: set[str]
) -> list[dict[str, Any]]:
    """Distinct abilities cast by `wow_class` across every ingested fight, for the /setup/ Logs
    tab's "browse casts by class" picker -- so officers can spot and categorize a class's
    cooldowns without knowing WCL's exact ability spelling up front.

    Casts only carry a numeric sourceID, not the caster's class, so each fight's own
    `player_details` roster is used to resolve sourceID -> class before matching. Excludes the
    "fake" per-tick events channeled spells generate (see bot/wcl_analysis.py) and anything
    already tracked for this class.
    """
    found: dict[str, str | None] = {}
    rows = await session.execute(
        select(FightRawEvents.casts, FightRawEvents.player_details)
    )
    for casts, player_details in rows:
        if isinstance(player_details, list):
            continue
        class_by_source_id = {
            player["id"]: spaced_class_name(player["type"])
            for role_players in player_details.values()
            for player in role_players
        }
        for cast in casts:
            if cast.get("fake"):
                continue
            name = cast.get("ability_name")
            if (
                name
                and name not in exclude_names
                and class_by_source_id.get(cast.get("sourceID")) == wow_class
            ):
                found.setdefault(name, cast.get("ability_icon"))
    return [{"name": name, "icon": icon} for name, icon in sorted(found.items())]
