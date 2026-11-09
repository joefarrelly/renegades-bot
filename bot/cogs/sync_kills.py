"""Syncs mythic boss kills from the Blizzard character encounters API, running daily at 1am UTC.

Also drives the rest of the nightly sync loop, see run_nightly_sync() below.
"""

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
from bot.config import settings
from bot.loop_guard import keep_loop_alive
from bot.wcl_phases import sync_boss_example_phases
from bot.wcl_reanalyze import reanalyze_fights
from bot.wcl_talents import sync_talent_nodes
from shared.database import AsyncSessionLocal
from shared.models import (
    Boss,
    Raider,
    RaiderCurrentGear,
    RaiderGearSnapshot,
    RaiderKill,
)
from shared.roster import history_sync_scope
from shared.season_resolution import current_season

# Blizzard's equipment-slot enum -> the lowercase slug Raidbots uses in a Droptimizer report's
# profileset results (see bot/raidbots_client.py): shared vocabulary so RaiderSeenItem rows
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
                select(Raider).where(Raider.is_active == True)  # noqa: E712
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
                try:
                    killed_names = await _fetch_mythic_kills(
                        client, token, raider.realm_slug, raider.character_name
                    )
                except httpx.TransportError as exc:
                    log.warning(
                        "Kill sync: skipped %s, Blizzard request failed: %r",
                        raider.character_name,
                        exc,
                    )
                    continue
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
    profile can be built straight from the DB: see shared/simc_profile.py) and their
    race/level onto Raider itself, both from Blizzard calls already being made for other reasons
    (fetch_character_equipment_full was already fetched for BIS-tab item_id/name/item_level/tier).
    Also deletes any RaiderCurrentGear row for a slot no longer present in the fetched payload
    (e.g. off_hand, after switching to a weapon that leaves it empty), so a stale row can't
    outlive the gear change that stopped filling it -- confirmed real that a raider's off_hand
    row survived unequipping the item that used it, then got fed into a later SimC profile as
    still-equipped, which QE Live's Import Gear then flagged as an invalid armor-type/slot
    combination (main_hand + a leftover off_hand that shouldn't coexist).
    Doesn't commit: the caller decides whether this is one raider (a single "Refresh Gear"
    click, /raid/'s roster route) or a whole nightly batch (sync_gear below).

    Returns items_touched. Caller is responsible for committing `session`.
    """
    equipped = await fetch_character_equipment_full(
        client, token, raider.realm_slug, raider.character_name
    )
    now = datetime.datetime.now(tz=datetime.timezone.utc)
    items_touched = 0
    # Average item level across the real gear slots only (excludes shirt/tabard, which Blizzard's
    # own equipment payload includes but _SLOT_SLUGS doesn't map). A two-handed weapon leaves
    # off_hand absent entirely rather than returning a zero-item-level entry: confirmed against
    # a real character sheet's own average that Blizzard counts the main-hand item level a second
    # time for the empty off_hand slot (not a 15-slot average), so item_levels_by_slot is patched
    # up below before averaging.
    item_levels_by_slot: dict[str, int] = {}
    fetched_slots: set[str] = set()
    for entry in equipped:
        slot = _SLOT_SLUGS.get(entry["slot"])
        if slot is None:
            continue
        fetched_slots.add(slot)
        item_levels_by_slot[slot] = entry["item_level"]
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
        existing.venomforged = entry["venomforged"]
        existing.socket_count = entry["socket_count"]
        existing.updated_at = now
        items_touched += 1

    # Only clears stale slots off a real, non-empty payload: fetch_character_equipment_full
    # returns [] on a 404/HTTP error, and an empty `fetched_slots` would otherwise wipe every
    # RaiderCurrentGear row for this raider on what's just a transient Blizzard API failure.
    if equipped:
        stale_rows = list(
            await session.scalars(
                select(RaiderCurrentGear).where(
                    RaiderCurrentGear.raider_id == raider.id,
                    RaiderCurrentGear.slot.not_in(fetched_slots),
                )
            )
        )
        for row in stale_rows:
            await session.delete(row)

    profile = await fetch_character_profile_summary(
        client, token, raider.realm_slug, raider.character_name
    )
    if profile is not None:
        raider.race = profile["race_name"]
        raider.level = profile["level"]

    if item_levels_by_slot:
        if "off_hand" not in item_levels_by_slot and "main_hand" in item_levels_by_slot:
            item_levels_by_slot["off_hand"] = item_levels_by_slot["main_hand"]
        today = now.date()
        snapshot = await session.scalar(
            select(RaiderGearSnapshot).where(
                RaiderGearSnapshot.raider_id == raider.id,
                RaiderGearSnapshot.date == today,
            )
        )
        if snapshot is None:
            snapshot = RaiderGearSnapshot(raider_id=raider.id, date=today)
            session.add(snapshot)
        values = list(item_levels_by_slot.values())
        snapshot.equipped_item_level = sum(values) / len(values)
        # Same current-season idiom as WeeklyVault.season_id, resolved per call rather than
        # passed in from the caller, since this function is called from two different call sites
        # (the 2-hourly batch below, and /raid/'s single-raider "Refresh Gear" button).
        season = await current_season(session)
        snapshot.season_id = season.id if season else None

    return items_touched


async def sync_gear() -> tuple[int, int]:
    """Syncs every active raider's currently-equipped gear (and race/level) via
    sync_raider_gear_and_profile: a live per-slot snapshot, overwritten every 2 hours (driven
    by bot/cogs/sync_vault.py:run_checks_sync(), not the nightly loop in this module). Not
    filtered to discord_id IS NOT NULL, same as every /checks/ sync: gear-checking doesn't need
    Discord for anything. Also covers raiders deactivated within shared/roster.py:SYNC_GRACE,
    since the daily RaiderGearSnapshot it upserts can't be backfilled for missed days.
    Returns (raiders_checked, items_touched).
    """
    try:
        token = await get_token()
    except httpx.HTTPError as exc:
        log.error("Failed to get Blizzard token for gear sync: %s", exc)
        return 0, 0

    async with AsyncSessionLocal() as session:
        raiders = list(
            await session.scalars(
                select(Raider).where(
                    history_sync_scope(datetime.datetime.now(tz=datetime.timezone.utc))
                )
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


async def run_nightly_sync(include_talents: bool = False) -> None:
    """Runs every step of the nightly sync in sequence: wowaudit raids/roster, talent nodes (only
    weekly from the scheduled loop, but always when include_talents=True), cached boss phase
    data, and fight reanalysis. Kills/mounts/gear are not part of this loop: they run on the
    same 2-hour schedule as Vault instead (bot/cogs/sync_vault.py:run_checks_sync()). wowaudit
    sync runs first so the rest of the loop (and the post-sim wowaudit wishlist upload,
    sync_droptimizer_sims.py/sync_qe_upgrade_finder.py) sees an up-to-date active-raider set and
    wowaudit_id, rather than only ever refreshing when an officer clicks /raid/'s manual Sync
    button. Safe to call outside the scheduled loop (see the "Run nightly sync now" admin trigger
    in web/routers/admin.py) since it only awaits I/O-bound steps directly:
    reanalyze_fights() is CPU-bound with no `await` in its per-fight loop, so this is only
    called directly from the bot process, never from a web request handler (see
    bot.wcl_reanalyze.spawn_reanalyze_subprocess for the web-safe equivalent).
    """
    # Deferred import: web.routers.raid imports sync_raider_gear_and_profile from this module
    # (for /raid/'s "Refresh Gear" button) at module load time, so importing run_wowaudit_sync
    # from there at this module's own top level would be circular.
    from web.routers.raid import run_wowaudit_sync

    async with AsyncSessionLocal() as session:
        try:
            raids_msg, roster_msg = await run_wowaudit_sync(session)
        except httpx.HTTPError as exc:
            log.error("wowaudit sync failed: %s", exc)
        else:
            await session.commit()
            log.info("wowaudit sync: %s %s", raids_msg, roster_msg)

    if include_talents:
        node_count, cooldown_count = await sync_talent_nodes()
        log.info("Talent node sync: %d nodes, %d cooldowns", node_count, cooldown_count)

    checked, updated = await sync_boss_example_phases()
    log.info("Boss phase cache: %d bosses checked, %d updated", checked, updated)

    # DB-only, no WCL/Blizzard API calls: picks up any TrackedAbility icons self-healed
    # since the last run and backfills them onto already-ingested pulls.
    updated, skipped = await reanalyze_fights()
    log.info("Fight reanalysis: %d updated, %d skipped", updated, skipped)


class SyncKills(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.sync_loop.start()

    def cog_unload(self) -> None:
        self.sync_loop.cancel()

    @tasks.loop(time=datetime.time(hour=1, minute=0, tzinfo=datetime.timezone.utc))
    @keep_loop_alive("Nightly sync")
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
