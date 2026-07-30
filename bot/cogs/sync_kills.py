"""Syncs mythic boss kills from the Blizzard character encounters API, running daily at 1am UTC."""

import datetime
import logging

import httpx
from discord.ext import commands, tasks
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.blizzard import (
    fetch_character_equipment_full,
    fetch_character_profile_summary,
    get_token,
)
from bot.cogs.mounts import sync_mounts
from bot.config import settings
from bot.simc_default_profiles import fetch_default_profiles
from bot.wcl_phases import sync_boss_example_phases
from bot.wcl_reanalyze import reanalyze_all_fights
from bot.wcl_talents import sync_talent_nodes
from shared.database import AsyncSessionLocal
from shared.models import (
    Boss,
    Raider,
    RaiderCurrentGear,
    RaiderKill,
    SimcDefaultProfile,
)

# Blizzard's equipment-slot enum -> the lowercase slug Raidbots uses in a Droptimizer report's
# profileset results (see bot/raidbots_client.py) -- shared vocabulary so RaiderSeenItem rows
# line up against DroptimizerSim.results[].slot with no further translation at read time.
_SLOT_SLUGS = {
    "HEAD": "head",
    "NECK": "neck",
    "SHOULDER": "shoulder",
    "BACK": "back",
    "CHEST": "chest",
    "WRIST": "wrist",
    "HANDS": "hands",
    "WAIST": "waist",
    "LEGS": "legs",
    "FEET": "feet",
    "FINGER_1": "finger1",
    "FINGER_2": "finger2",
    "TRINKET_1": "trinket1",
    "TRINKET_2": "trinket2",
    "MAIN_HAND": "main_hand",
    "OFF_HAND": "off_hand",
}

TALENT_SYNC_WEEKDAY = 0  # Monday; talent trees rarely change, so weekly is plenty

log = logging.getLogger(__name__)

_ENCOUNTERS_URL = (
    "https://{region}.api.blizzard.com"
    "/profile/wow/character/{realm}/{name}/encounters/raids"
    "?namespace=profile-{region}&locale=en_US"
)


async def _fetch_mythic_kills(
    client: httpx.AsyncClient, token: str, realm: str, name: str
) -> set[str]:
    """Return the set of boss names this character has killed on mythic."""
    url = _ENCOUNTERS_URL.format(
        region=settings.bnet_region,
        realm=realm,
        name=name.lower(),
    )
    try:
        resp = await client.get(url, headers={"Authorization": f"Bearer {token}"})
        if resp.status_code == 404:
            return set()
        resp.raise_for_status()
    except httpx.HTTPStatusError as exc:
        log.warning("Encounters API error for %s-%s: %s", name, realm, exc)
        return set()

    killed: set[str] = set()
    for expansion in resp.json().get("expansions", []):
        for instance in expansion.get("instances", []):
            for mode in instance.get("modes", []):
                if mode.get("difficulty", {}).get("type") != "MYTHIC":
                    continue
                for enc in mode.get("progress", {}).get("encounters", []):
                    if enc.get("completed_count", 0) > 0:
                        killed.add(enc["encounter"]["name"].lower())
    return killed


async def sync_kills() -> tuple[int, int]:
    """Sync mythic kill records for all active raiders. Returns (raiders_checked, kills_added)."""
    try:
        token = await get_token()
    except httpx.HTTPError as exc:
        log.error("Failed to get Blizzard token for kill sync: %s", exc)
        return 0, 0

    async with AsyncSessionLocal() as session:
        raiders = list(
            await session.scalars(
                select(Raider).where(
                    Raider.is_active == True,  # noqa: E712
                    Raider.discord_id.is_not(None),
                )
            )
        )
        # Load all boss names → id mapping (case-insensitive)
        bosses = list(await session.scalars(select(Boss)))
        boss_by_name: dict[str, int] = {b.name.lower(): b.id for b in bosses}

        if not boss_by_name:
            log.info("Kill sync skipped: no bosses in DB yet")
            return 0, 0

        kills_added = 0
        async with httpx.AsyncClient(timeout=15) as client:
            for raider in raiders:
                killed_names = await _fetch_mythic_kills(
                    client, token, raider.realm_slug, raider.character_name
                )
                for boss_name in killed_names:
                    boss_id = boss_by_name.get(boss_name)
                    if boss_id is None:
                        continue
                    existing = await session.scalar(
                        select(RaiderKill).where(
                            RaiderKill.raider_id == raider.id,
                            RaiderKill.boss_id == boss_id,
                        )
                    )
                    if existing is None:
                        session.add(RaiderKill(raider_id=raider.id, boss_id=boss_id))
                        kills_added += 1

        await session.commit()

    return len(raiders), kills_added


async def sync_raider_gear_and_profile(
    client: httpx.AsyncClient,
    token: str,
    session: AsyncSession,
    raider: Raider,
) -> int:
    """Syncs one raider's currently-equipped gear into RaiderCurrentGear (a live per-slot
    snapshot feeding /raid/'s BIS tab, now also carrying bonus_ids/gem_ids/enchant_id so a SimC
    profile can be built straight from the DB -- see shared/simc_profile.py) and their
    race/level onto Raider itself, both from Blizzard calls already being made for other reasons
    (fetch_character_equipment_full was already fetched for BIS-tab item_id/name/item_level/tier;
    fetch_character_profile_summary is the same call web/routers/simc_export.py already makes).
    Doesn't commit -- the caller decides whether this is one raider (a single "Refresh Gear"
    click, /raid/'s roster route) or a whole nightly batch (sync_gear below).

    Returns items_touched. Caller is responsible for committing `session`.
    """
    equipped = await fetch_character_equipment_full(
        client, token, raider.realm_slug, raider.character_name
    )
    now = datetime.datetime.now(tz=datetime.timezone.utc)
    items_touched = 0
    for entry in equipped:
        slot = _SLOT_SLUGS.get(entry["slot"])
        if slot is None:
            continue
        existing = await session.scalar(
            select(RaiderCurrentGear).where(
                RaiderCurrentGear.raider_id == raider.id,
                RaiderCurrentGear.slot == slot,
            )
        )
        if existing is None:
            existing = RaiderCurrentGear(raider_id=raider.id, slot=slot)
            session.add(existing)
        existing.item_id = entry["item_id"]
        existing.name = entry["name"]
        existing.item_level = entry["item_level"]
        existing.tier = entry["tier"]
        existing.bonus_ids = entry["bonus_ids"]
        existing.gem_ids = entry["gem_ids"]
        existing.enchant_id = entry["enchant_id"]
        existing.updated_at = now
        items_touched += 1

    profile = await fetch_character_profile_summary(
        client, token, raider.realm_slug, raider.character_name
    )
    if profile is not None:
        raider.race = profile["race_name"]
        raider.level = profile["level"]

    return items_touched


async def sync_gear() -> tuple[int, int]:
    """Syncs every active raider's currently-equipped gear (and race/level) via
    sync_raider_gear_and_profile -- a live per-slot snapshot, overwritten each night. Not
    filtered to discord_id IS NOT NULL like sync_kills/sync_mounts -- gear-checking doesn't need
    Discord for anything. Returns (raiders_checked, items_touched).
    """
    try:
        token = await get_token()
    except httpx.HTTPError as exc:
        log.error("Failed to get Blizzard token for gear sync: %s", exc)
        return 0, 0

    async with AsyncSessionLocal() as session:
        raiders = list(
            await session.scalars(
                select(Raider).where(Raider.is_active == True)  # noqa: E712
            )
        )
        items_touched = 0
        async with httpx.AsyncClient(timeout=15) as client:
            for raider in raiders:
                items_touched += await sync_raider_gear_and_profile(
                    client, token, session, raider
                )

        await session.commit()

    return len(raiders), items_touched


async def sync_simc_default_profiles() -> tuple[int, int]:
    """Refreshes SimcDefaultProfile from the SimulationCraft repo's current-tier profiles
    folder (see bot/simc_default_profiles.py). Returns (fetched, updated) -- cheap enough
    (~1 request per profile, ~35 total) to run unconditionally every night rather than gating it
    like the weekly talent-node sync.
    """
    async with httpx.AsyncClient(timeout=30) as client:
        try:
            profiles = await fetch_default_profiles(client)
        except httpx.HTTPError as exc:
            log.error("Failed to fetch SimC default profiles: %s", exc)
            return 0, 0
    if not profiles:
        return 0, 0

    now = datetime.datetime.now(tz=datetime.timezone.utc)
    async with AsyncSessionLocal() as session:
        existing = list(await session.scalars(select(SimcDefaultProfile)))
        existing_by_filename = {row.filename: row for row in existing}
        fetched_filenames = {p["filename"] for p in profiles}

        for profile in profiles:
            row = existing_by_filename.get(profile["filename"])
            if row is None:
                row = SimcDefaultProfile(filename=profile["filename"])
                session.add(row)
            row.label = profile["label"]
            row.season = profile["season"]
            row.raw_text = profile["raw_text"]
            row.source_url = profile["source_url"]
            row.updated_at = now

        # Prune profiles no longer in the repo (e.g. a variant build removed, or the tier
        # folder itself rolled over) rather than leaving stale rows behind.
        for row in existing:
            if row.filename not in fetched_filenames:
                await session.delete(row)

        await session.commit()

    return len(profiles), len(profiles)


async def run_nightly_sync(include_talents: bool = False) -> None:
    """Runs every step of the nightly sync in sequence: Blizzard kills/mounts, talent nodes
    (only weekly from the scheduled loop, but always when include_talents=True), cached boss
    phase data, and fight reanalysis. Safe to call outside the scheduled loop (see the "Run
    nightly sync now" admin trigger in web/routers/admin.py) since it only awaits I/O-bound
    steps directly -- reanalyze_all_fights() is CPU-bound with no `await` in its per-fight loop,
    so this is only called directly from the bot process, never from a web request handler (see
    bot.wcl_reanalyze.spawn_reanalyze_subprocess for the web-safe equivalent).
    """
    checked, added = await sync_kills()
    log.info("Kill sync: %d raiders checked, %d new kills", checked, added)
    checked, updated = await sync_mounts()
    log.info("Mount sync: %d raiders checked, %d statuses updated", checked, updated)
    if include_talents:
        node_count, cooldown_count = await sync_talent_nodes()
        log.info("Talent node sync: %d nodes, %d cooldowns", node_count, cooldown_count)

    checked, updated = await sync_boss_example_phases()
    log.info("Boss phase cache: %d bosses checked, %d updated", checked, updated)

    checked, touched = await sync_gear()
    log.info("Gear sync: %d raiders checked, %d items touched", checked, touched)

    fetched, updated = await sync_simc_default_profiles()
    log.info("SimC default profiles: %d fetched, %d updated", fetched, updated)

    # DB-only, no WCL/Blizzard API calls -- picks up any TrackedAbility icons self-healed
    # since the last run and backfills them onto already-ingested pulls.
    updated, skipped = await reanalyze_all_fights()
    log.info("Fight reanalysis: %d updated, %d skipped", updated, skipped)


class SyncKills(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.sync_loop.start()

    def cog_unload(self) -> None:
        self.sync_loop.cancel()

    @tasks.loop(time=datetime.time(hour=1, minute=0, tzinfo=datetime.timezone.utc))
    async def sync_loop(self) -> None:
        log.info("Starting daily sync...")
        include_talents = (
            datetime.datetime.now(tz=datetime.timezone.utc).weekday()
            == TALENT_SYNC_WEEKDAY
        )
        await run_nightly_sync(include_talents=include_talents)

    @sync_loop.before_loop
    async def before_sync(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(SyncKills(bot))
