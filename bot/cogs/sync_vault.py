"""Syncs each active raider's weekly Great Vault progress (Raid + Mythic+ rows) from the
Blizzard API, running every 2 hours. See shared/models.py:WeeklyVault for why this needs a
periodic sync rather than being computed live like the Kills tracker.
"""

import datetime
import logging

import httpx
from discord.ext import commands, tasks
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.blizzard import (
    fetch_character_mplus_current_period,
    fetch_character_raid_encounters,
    get_token,
)
from shared.database import AsyncSessionLocal
from shared.models import Boss, Raider, Tier, WeeklyVault
from shared.vault import LONDON, RESET_TIME, current_week_start

log = logging.getLogger(__name__)

SYNC_INTERVAL_HOURS = 2


async def _current_season(session: AsyncSession) -> tuple[str | None, set[str]]:
    """Newest `Tier.season` and its lowercase boss names -- same "default to newest" idiom as
    web/season.py:resolve_season, reimplemented here rather than imported since that helper is
    web-request-shaped (takes a `requested` override) and this call site has no such override.
    """
    newest_season = await session.scalar(
        select(Tier.season).order_by(Tier.season.desc()).limit(1)
    )
    if newest_season is None:
        return None, set()
    bosses = list(
        await session.scalars(
            select(Boss).join(Tier).where(Tier.season == newest_season)
        )
    )
    return newest_season, {b.name.lower() for b in bosses}


def _raid_kills_this_week(
    encounters: list[dict], season_boss_names: set[str], week_start: datetime.date
) -> list[dict]:
    window_start = datetime.datetime.combine(week_start, RESET_TIME, tzinfo=LONDON)
    window_end = window_start + datetime.timedelta(days=7)
    # Blizzard lists some raid instances twice (confirmed real: identical encounter/timestamp
    # data repeated under two different journal instance ids in the same response, same kind of
    # cross-listing quirk as DroptimizerJob's raid_instance_id handling for Sporefall). Since the
    # weekly lockout means a boss can only earn credit at one difficulty per week anyway, keying
    # by boss name naturally collapses both the API's duplicate listing and any lockout-adjacent
    # oddity down to one entry per boss.
    kills_by_boss: dict[str, dict] = {}
    for enc in encounters:
        if enc["boss_name"].lower() not in season_boss_names:
            continue
        timestamp_ms = enc["last_kill_timestamp"]
        if timestamp_ms is None:
            continue
        killed_at = datetime.datetime.fromtimestamp(
            timestamp_ms / 1000, tz=datetime.timezone.utc
        )
        if window_start <= killed_at < window_end:
            kills_by_boss[enc["boss_name"]] = {
                "boss": enc["boss_name"],
                "difficulty": enc["difficulty_type"],
            }
    return list(kills_by_boss.values())


async def sync_vault() -> tuple[int, int]:
    """Upserts this week's WeeklyVault row for every active, Discord-linked raider. Returns
    (raiders_checked, rows_updated).
    """
    try:
        token = await get_token()
    except httpx.HTTPError as exc:
        log.error("Failed to get Blizzard token for vault sync: %s", exc)
        return 0, 0

    week_start = current_week_start()
    now = datetime.datetime.now(tz=datetime.timezone.utc)

    async with AsyncSessionLocal() as session:
        raiders = list(
            await session.scalars(
                select(Raider).where(
                    Raider.is_active == True,  # noqa: E712
                    Raider.discord_id.is_not(None),
                )
            )
        )
        season, season_boss_names = await _current_season(session)

        rows_updated = 0
        async with httpx.AsyncClient(timeout=15) as client:
            for raider in raiders:
                encounters = await fetch_character_raid_encounters(
                    client, token, raider.realm_slug, raider.character_name
                )
                raid_kills = _raid_kills_this_week(
                    encounters, season_boss_names, week_start
                )
                mplus_runs = await fetch_character_mplus_current_period(
                    client, token, raider.realm_slug, raider.character_name
                )

                existing = await session.scalar(
                    select(WeeklyVault).where(
                        WeeklyVault.raider_id == raider.id,
                        WeeklyVault.week_start == week_start,
                    )
                )
                if existing is None:
                    existing = WeeklyVault(raider_id=raider.id, week_start=week_start)
                    session.add(existing)
                existing.raid_kills = raid_kills
                existing.mplus_runs = mplus_runs
                existing.season = season
                existing.synced_at = now
                rows_updated += 1

        await session.commit()

    return len(raiders), rows_updated


class SyncVault(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.sync_loop.start()

    def cog_unload(self) -> None:
        self.sync_loop.cancel()

    @tasks.loop(hours=SYNC_INTERVAL_HOURS)
    async def sync_loop(self) -> None:
        checked, updated = await sync_vault()
        log.info("Vault sync: %d raiders checked, %d rows updated", checked, updated)

    @sync_loop.before_loop
    async def before_sync(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(SyncVault(bot))
