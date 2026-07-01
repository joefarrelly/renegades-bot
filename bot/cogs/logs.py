"""Ingests Warcraft Logs reports for post-raid death/cooldown analysis.

No slash command: ingestion is fully automatic, polling only during the guild's raid windows
so the bot isn't hitting the WCL API the rest of the week. Edit RAID_DAYS/RAID_START/RAID_END
by hand when the raid schedule changes for a new season.
"""

import logging
from collections import defaultdict
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
from discord.ext import commands, tasks
from sqlalchemy import delete, select

from bot.config import settings
from bot.wcl_analysis import analyze_fight
from bot.wcl_client import (
    ReportArchivedError,
    fetch_player_details,
    fetch_recent_reports,
    fetch_report_events,
    fetch_report_fights,
    get_token,
)
from bot.wcl_cooldowns import defensive_buffs_filter_expression
from shared.database import AsyncSessionLocal
from shared.models import Fight, FightRawEvents, WarcraftLogsReport

log = logging.getLogger(__name__)

LONDON = ZoneInfo("Europe/London")
# Monday only matters at the start of a season; left enabled year-round since an idle poll on a
# non-raid Monday just finds nothing and costs one cheap API call.
RAID_DAYS = {0, 2, 3}  # Monday, Wednesday, Thursday
RAID_START = time(
    19, 0
)  # 30 min before pulls start, since logging is usually on before raid
RAID_END = time(23, 30)
POST_RAID_BUFFER = timedelta(hours=1)  # catch the log finishing upload after raid ends

# Confirmed against this guild's zone via reportData.report.zone.difficulties; consistent with
# WCL's standard retail raid difficulty IDs.
DIFFICULTY_NAMES = {1: "LFR", 3: "Normal", 4: "Heroic", 5: "Mythic"}


def _is_raid_polling_time(now: datetime) -> bool:
    for day_offset in (0, 1):
        candidate_date = (now - timedelta(days=day_offset)).date()
        if candidate_date.weekday() not in RAID_DAYS:
            continue
        window_start = datetime.combine(candidate_date, RAID_START, tzinfo=LONDON)
        window_end = (
            datetime.combine(candidate_date, RAID_END, tzinfo=LONDON) + POST_RAID_BUFFER
        )
        if window_start <= now <= window_end:
            return True
    return False


def _relative_to_fight_start(events: list[dict], fight_start: int) -> list[dict]:
    """WCL event timestamps are relative to report start; normalize to relative-to-fight-start."""
    return [{**e, "timestamp": e["timestamp"] - fight_start} for e in events]


def _group_by_fight(events: list[dict]) -> dict[int, list[dict]]:
    grouped: dict[int, list[dict]] = defaultdict(list)
    for event in events:
        grouped[event["fight"]].append(event)
    return grouped


def _annotate_ability_names(
    events: list[dict], ability_lookup: dict[int, str]
) -> list[dict]:
    """Resolve abilityGameID/killingAbilityGameID to names via the report's ability list."""
    annotated = []
    for event in events:
        event = dict(event)
        if "abilityGameID" in event:
            event["ability_name"] = ability_lookup.get(event["abilityGameID"])
        if "killingAbilityGameID" in event:
            event["killing_ability_name"] = ability_lookup.get(
                event["killingAbilityGameID"]
            )
        annotated.append(event)
    return annotated


async def _ingest_report_data(client: httpx.AsyncClient, token: str, code: str) -> None:
    """Ingest a report, or pick up any fights finished since the last ingest.

    On raid nights the report exists on WCL from the moment live logging starts, with fights
    appended as each pull ends — so this can't be a one-shot "skip if report_code exists"
    ingest, or a poll partway through raid would permanently miss the rest of the night. Safe
    to call repeatedly: only newly-finished fights (by wcl_fight_id) are ever fetched/inserted.
    """
    report = await fetch_report_fights(client, token, code)
    if report is None:
        return

    actors = report["masterData"]["actors"]
    ability_lookup = {a["gameID"]: a["name"] for a in report["masterData"]["abilities"]}
    report_end_dt = datetime.fromtimestamp(report["endTime"] / 1000, tz=timezone.utc)

    async with AsyncSessionLocal() as session:
        db_report = await session.scalar(
            select(WarcraftLogsReport).where(WarcraftLogsReport.report_code == code)
        )
        if db_report is None:
            db_report = WarcraftLogsReport(
                report_code=code,
                title=report["title"],
                start_time=datetime.fromtimestamp(
                    report["startTime"] / 1000, tz=timezone.utc
                ),
                end_time=report_end_dt,
                imported_at=datetime.now(tz=timezone.utc),
            )
            session.add(db_report)
            await session.flush()
            existing_fight_ids: set[int] = set()
        else:
            db_report.end_time = report_end_dt
            existing_fights = list(
                await session.scalars(
                    select(Fight)
                    .where(Fight.report_id == db_report.id)
                    .order_by(Fight.pull_number)
                )
            )

            # A live pull can carry a real (non-zero) encounterID at the moment we first poll
            # it, then get reclassified as filler by WCL once the report is finalized — this is
            # the boss-reset case, where a pull starts and is instantly reset. Re-check
            # previously-stored fights against the current fights list on every poll and drop
            # any WCL now considers filler, renumbering pull_number so the rest stay contiguous.
            current_by_id = {f["id"]: f for f in report["fights"]}
            stale = [
                f
                for f in existing_fights
                if not current_by_id.get(f.wcl_fight_id, {}).get("encounterID")
            ]
            if stale:
                stale_ids = {f.id for f in stale}
                await session.execute(
                    delete(FightRawEvents).where(FightRawEvents.fight_id.in_(stale_ids))
                )
                await session.execute(delete(Fight).where(Fight.id.in_(stale_ids)))
                existing_fights = [f for f in existing_fights if f.id not in stale_ids]
                for i, f in enumerate(existing_fights, start=1):
                    f.pull_number = i
                await session.flush()

            existing_fight_ids = {f.wcl_fight_id for f in existing_fights}

        # A live report has no zone yet on the poll that first discovers it; WCL only
        # classifies title/zone once logging is underway, so re-check on every poll rather
        # than only capturing these at creation.
        db_report.title = report["title"]
        db_report.zone_name = report["zone"]["name"] if report.get("zone") else None
        db_report.owner_name = report["owner"]["name"] if report.get("owner") else None

        # encounterID == 0 marks filler/trash segments (travel, non-boss pulls between
        # encounters) rather than an actual boss pull — never store those as fights.
        new_fights = [
            f
            for f in report["fights"]
            if f["id"] not in existing_fight_ids and f.get("encounterID")
        ]
        if not new_fights:
            await session.commit()
            return

        # Only fetch events covering the newly finished fights, not the whole report again —
        # matters a lot on raid night, where this runs every 15 minutes for hours.
        events_start = min(f["startTime"] for f in new_fights)
        try:
            deaths_by_fight = _group_by_fight(
                await fetch_report_events(
                    client, token, code, "Deaths", events_start, report["endTime"]
                )
            )
            damage_by_fight = _group_by_fight(
                await fetch_report_events(
                    client, token, code, "DamageTaken", events_start, report["endTime"]
                )
            )
            casts_by_fight = _group_by_fight(
                await fetch_report_events(
                    client, token, code, "Casts", events_start, report["endTime"]
                )
            )
            buffs_by_fight = _group_by_fight(
                await fetch_report_events(
                    client,
                    token,
                    code,
                    "Buffs",
                    events_start,
                    report["endTime"],
                    filter_expression=defensive_buffs_filter_expression(),
                )
            )
        except ReportArchivedError:
            log.warning(
                "Skipping archived report %s (needs subscriber /user API access)", code
            )
            return

        pull_number = len(existing_fight_ids) + 1
        for fight in new_fights:
            fight_start = fight["startTime"]
            fight_end = fight["endTime"]
            deaths = _annotate_ability_names(
                _relative_to_fight_start(
                    deaths_by_fight.get(fight["id"], []), fight_start
                ),
                ability_lookup,
            )
            damage_taken = _annotate_ability_names(
                _relative_to_fight_start(
                    damage_by_fight.get(fight["id"], []), fight_start
                ),
                ability_lookup,
            )
            casts = _annotate_ability_names(
                _relative_to_fight_start(
                    casts_by_fight.get(fight["id"], []), fight_start
                ),
                ability_lookup,
            )
            buffs = _annotate_ability_names(
                _relative_to_fight_start(
                    buffs_by_fight.get(fight["id"], []), fight_start
                ),
                ability_lookup,
            )
            analysis = analyze_fight(actors, deaths, damage_taken, casts, buffs)
            # Per-fight, not per-report: gear/talents can change between pulls during
            # progression (reforges, gem/enchant swaps, talent respecs) — cheap enough
            # (~3 points flat) to capture accurately rather than assume a static loadout.
            player_details = await fetch_player_details(
                client, token, code, fight_start, fight_end
            )
            new_fight = Fight(
                report_id=db_report.id,
                wcl_fight_id=fight["id"],
                # WCL includes filler entries (e.g. unfinished trash pulls) with no name/
                # difficulty/kill status; fall back to sane defaults rather than erroring.
                boss_name=fight.get("name") or "Unknown",
                difficulty=DIFFICULTY_NAMES.get(
                    fight["difficulty"], str(fight["difficulty"])
                )
                if fight.get("difficulty") is not None
                else "",
                pull_number=pull_number,
                kill=bool(fight.get("kill")),
                duration_ms=fight_end - fight_start,
                analysis=analysis,
            )
            session.add(new_fight)
            await session.flush()
            session.add(
                FightRawEvents(
                    fight_id=new_fight.id,
                    deaths=deaths,
                    damage_taken=damage_taken,
                    casts=casts,
                    buffs=buffs,
                    player_details=player_details,
                )
            )
            pull_number += 1

        await session.commit()

    log.info(
        "Ingested %d new fight(s) from report %s (%s)",
        len(new_fights),
        code,
        report["title"],
    )


async def ingest_report(code: str) -> None:
    """Ingest a single report by code. Safe to call directly for manual/one-off ingestion."""
    token = await get_token()
    async with httpx.AsyncClient(timeout=60) as client:
        await _ingest_report_data(client, token, code)


async def poll_new_reports() -> None:
    """Find and ingest reports from the last day.

    Deliberately uses a fixed lookback rather than a cursor derived from our own stored
    end_time: a report grows throughout raid night, so its (fixed) startTime would fall
    further and further behind our last-seen end_time as fights are appended, and a
    cursor built from end_time would silently stop matching it. Listing reports is cheap
    (metadata only, no event cost), so a generous fixed window costs nothing extra —
    _ingest_report_data already skips reports/fights it has already seen.
    """
    token = await get_token()
    async with httpx.AsyncClient(timeout=60) as client:
        since_ms = int(
            (datetime.now(tz=timezone.utc) - timedelta(days=1)).timestamp() * 1000
        )
        reports = await fetch_recent_reports(
            client, token, settings.warcraftlogs_guild_id, since_ms
        )
        for report in reports:
            await _ingest_report_data(client, token, report["code"])


class Logs(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._poll.start()

    def cog_unload(self) -> None:
        self._poll.cancel()

    @tasks.loop(seconds=30)
    async def _poll(self) -> None:
        now = datetime.now(tz=LONDON)
        if not _is_raid_polling_time(now):
            return
        try:
            await poll_new_reports()
        except httpx.HTTPError as exc:
            log.error("Warcraft Logs poll failed: %s", exc)

    @_poll.before_loop
    async def _before_poll(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Logs(bot))
