"""Syncs mythic boss kills from the Blizzard character encounters API, running daily at 1am UTC."""

import datetime
import logging

import httpx
from discord.ext import commands, tasks
from sqlalchemy import select

from bot.blizzard import get_token
from bot.cogs.mounts import sync_mounts
from bot.config import settings
from bot.wcl_phases import sync_boss_example_phases
from bot.wcl_reanalyze import reanalyze_all_fights
from bot.wcl_talents import sync_talent_nodes
from shared.database import AsyncSessionLocal
from shared.models import Boss, Raider, RaiderKill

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

    if settings.wcl_ingestion_enabled:
        checked, updated = await sync_boss_example_phases()
        log.info("Boss phase cache: %d bosses checked, %d updated", checked, updated)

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
