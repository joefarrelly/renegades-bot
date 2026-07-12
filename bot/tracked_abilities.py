"""DB-backed access to shared.models.TrackedAbility -- the officer-managed registry of every
class defensive/external/raid cooldown and universal healthstone/healing/combat potion tracked
in Warcraft Logs pull analysis (replaces what used to be the hardcoded CLASS_COOLDOWNS dict).

Matched by ability name against WCL cast events rather than spell ID, since ability names are
stable across talent/scaling changes and WCL already resolves them for us.
"""

import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.wcl_analysis import spaced_class_name
from shared.models import AbilityCooldownExport, FightRawEvents, TrackedAbility

# Matches a `[1234] = {name = "Ability Name", cooldown = 180, class = "Druid", spec = "Feral"},`
# entry from a WoW addon SavedVariables file -- see parse_cooldown_export() for the exact table
# shape this expects.
_COOLDOWN_EXPORT_ENTRY = re.compile(
    r'\[(\d+)\]\s*=\s*\{name\s*=\s*"([^"]*)",\s*cooldown\s*=\s*(\d+),'
    r'\s*class\s*=\s*"([^"]*)",\s*spec\s*=\s*"([^"]*)"\}'
)


@dataclass
class ExportedAbility:
    name: str
    cooldown_seconds: int
    ability_id: int
    class_name: str | None
    spec_name: str | None
    icon: str | None = None


# TrackedAbility kinds shown on the per-boss consistency view (web/routers/logs.py) --
# interrupt/dispel are excluded since they're situational/fight-dependent rather than
# "press on cooldown" abilities. "death" is never a real TrackedAbility.kind (no officer ever
# sets it via /settings/ -- deaths need no setup at all, see
# web/routers/logs.py:_boss_consistency_context's synthetic Death ability), but is listed here
# too so the shared ordering/grouping logic in that module can sort it alongside real kinds
# without a second lookup table.
CONSISTENCY_KINDS = (
    "defensive",
    "external",
    "raid",
    "healing",
    "dps",
    "battle_res",
    "death",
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


def parse_cooldown_export(text: str) -> dict[int, ExportedAbility]:
    """Parses spellID -> (name, base-cooldown-seconds, class, spec) entries out of a WoW addon
    SavedVariables file, for the /settings/ Logs tab's cooldown import.

    Expects a saved global table shaped like:
        RenegadesExportDB = {
            [48792] = {name = "Icebound Fortitude", cooldown = 180, class = "Death Knight", spec = "Blood"},
            [55233] = {name = "Vampiric Blood", cooldown = 90, class = "Death Knight", spec = "Blood"},
        }
    Extracted with a regex rather than a real Lua parser -- SavedVariables files are Lua source
    in general, but this only ever needs to read a flat table our own addon wrote, so a small,
    dependency-free pattern match is enough and can't execute arbitrary code from an uploaded
    file.
    """
    return {
        int(spell_id): ExportedAbility(
            name=name,
            cooldown_seconds=int(seconds),
            ability_id=int(spell_id),
            class_name=class_name or None,
            spec_name=spec_name or None,
        )
        for spell_id, name, seconds, class_name, spec_name in _COOLDOWN_EXPORT_ENTRY.findall(
            text
        )
    }


async def store_cooldown_export(
    session: AsyncSession, abilities_by_id: dict[int, ExportedAbility]
) -> None:
    """Upserts every spellID/name/cooldown/class/spec entry from an addon export into
    AbilityCooldownExport, independent of which abilities are currently tracked, so the data is
    available to auto-fill a TrackedAbility's cooldown_seconds/ability_id whenever one is added
    later (see lookup_exported_cooldown, bot.wcl_reanalyze.lookup_ability) without needing the
    export re-uploaded.
    """
    existing = {
        row.ability_id: row
        for row in await session.scalars(select(AbilityCooldownExport))
        if row.ability_id in abilities_by_id
    }
    for ability_id, ability in abilities_by_id.items():
        row = existing.get(ability_id)
        if row:
            row.name = ability.name
            row.cooldown_seconds = ability.cooldown_seconds
            row.class_name = ability.class_name
            row.spec_name = ability.spec_name
            # Only overwrites icon when this upload actually has one -- the addon never does
            # (see ExportedAbility.icon), so re-uploading an addon export shouldn't erase an
            # icon the Blizzard talent sync already found for this spellID.
            if ability.icon is not None:
                row.icon = ability.icon
        else:
            session.add(
                AbilityCooldownExport(
                    ability_id=ability_id,
                    name=ability.name,
                    cooldown_seconds=ability.cooldown_seconds,
                    class_name=ability.class_name,
                    spec_name=ability.spec_name,
                    icon=ability.icon,
                )
            )


async def lookup_exported_cooldown(session: AsyncSession, name: str) -> int | None:
    """The most recently uploaded addon export's cooldown for `name`, if any -- used to
    auto-fill cooldown_seconds when a new TrackedAbility is added without one typed in.

    If multiple specs export an ability sharing this name (e.g. Feral's and Guardian's both
    named "Berserk"), an arbitrary one of them is returned -- TrackedAbility has no spec
    dimension to disambiguate further, so this is only ever a convenience auto-fill; an officer
    can always type the correct value in by hand.
    """
    return await session.scalar(
        select(AbilityCooldownExport.cooldown_seconds).where(
            AbilityCooldownExport.name == name
        )
    )


async def lookup_exported_ability_id(session: AsyncSession, name: str) -> int | None:
    """The most recently uploaded addon export's spellID for `name`, if any -- used as a
    fallback ability_id (see bot.wcl_reanalyze.lookup_ability) so a TrackedAbility's Wowhead
    link resolves immediately instead of waiting for a cast event in an ingested log. The
    same-name-different-spec caveat on lookup_exported_cooldown applies here too.
    """
    return await session.scalar(
        select(AbilityCooldownExport.ability_id).where(
            AbilityCooldownExport.name == name
        )
    )


async def lookup_exported_icon(session: AsyncSession, name: str) -> str | None:
    """The icon stored for `name` in AbilityCooldownExport, if any -- only ever populated by
    the Blizzard talent sync (bot.wcl_talents._fetch_spell_icons), since the addon can't read
    WCL's icon-name string client-side. Used as a fallback (see bot.wcl_reanalyze.lookup_ability)
    so a TrackedAbility gets an icon before anyone's cast it in an ingested log.
    """
    return await session.scalar(
        select(AbilityCooldownExport.icon).where(AbilityCooldownExport.name == name)
    )


async def backfill_tracked_abilities(session: AsyncSession) -> list[str]:
    """Applies newly available AbilityCooldownExport data onto already-tracked TrackedAbility
    rows, matching by name. Shared by the /settings/ addon-export upload
    (web/routers/settings.py:import_cooldowns) and the nightly Blizzard talent-cooldown sync
    (bot.wcl_talents.sync_talent_nodes) -- both populate AbilityCooldownExport from different
    sources (client addon export vs. Blizzard's Talent Tree API) and both want the same
    already-tracked rows updated afterwards. cooldown_seconds is overwritten whenever a newly
    known value differs (real cooldowns are game data, not something derivable from our logs);
    ability_id/icon only fill in if still unset, so they don't clobber values already resolved
    from an actual WCL cast event (see bot.wcl_reanalyze.lookup_ability), which is considered
    more authoritative. Returns the names of abilities that were updated.
    """
    tracked_abilities = list(await session.scalars(select(TrackedAbility)))
    updated = []
    for ability in tracked_abilities:
        changed = False
        cooldown = await lookup_exported_cooldown(session, ability.name)
        if cooldown is not None and cooldown != ability.cooldown_seconds:
            ability.cooldown_seconds = cooldown
            changed = True
        if ability.ability_id is None:
            ability_id = await lookup_exported_ability_id(session, ability.name)
            if ability_id is not None:
                ability.ability_id = ability_id
                changed = True
        if ability.icon is None:
            icon = await lookup_exported_icon(session, ability.name)
            if icon is not None:
                ability.icon = icon
                changed = True
        if changed:
            updated.append(ability.name)
    return updated


async def browse_class_abilities(
    session: AsyncSession, wow_class: str, exclude_names: set[str]
) -> list[dict[str, Any]]:
    """Distinct abilities available for `wow_class`, for the /settings/ Logs tab's "browse casts by
    class" picker -- so officers can spot and categorize a class's cooldowns without knowing
    WCL's exact ability spelling up front.

    Merges two sources: abilities actually cast by this class in our ingested logs
    (source="log"), and abilities known for this class from AbilityCooldownExport (source=
    "export" -- populated from either the RenegadesExport addon or Blizzard's Talent Tree API,
    see bot.wcl_talents.sync_talent_nodes) that haven't been cast in a log yet. This surfaces
    talent-tree cooldowns for classes/specs officers don't actively raid on, which would
    otherwise never show up here until someone actually used them in a pull. Log-sourced results
    always take priority over export-sourced ones for the same name, since a real cast confirms
    it's actually used; export-sourced icons are only present if the Blizzard talent sync found
    one (see bot.wcl_talents._fetch_spell_icons), not for anything only ever addon-uploaded.

    Casts only carry a numeric sourceID, not the caster's class, so each fight's own
    `player_details` roster is used to resolve sourceID -> class before matching. Excludes the
    "fake" per-tick events channeled spells generate (see bot/wcl_analysis.py) and anything
    already tracked for this class.
    """
    found: dict[str, tuple[str | None, int | None]] = {}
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
                found.setdefault(
                    name, (cast.get("ability_icon"), cast.get("abilityGameID"))
                )

    results = [
        {"name": name, "icon": icon, "ability_id": ability_id, "source": "log"}
        for name, (icon, ability_id) in sorted(found.items())
    ]

    exported = await session.scalars(
        select(AbilityCooldownExport).where(
            AbilityCooldownExport.class_name == wow_class
        )
    )
    seen_names = set(found)
    for row in exported:
        if row.name in exclude_names or row.name in seen_names:
            continue
        seen_names.add(row.name)
        results.append(
            {
                "name": row.name,
                "icon": row.icon,
                "ability_id": row.ability_id,
                "source": "export",
            }
        )

    return sorted(results, key=lambda r: r["name"])
