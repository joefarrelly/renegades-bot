"""Ingests Warcraft Logs reports for post-raid death/cooldown analysis.

No slash command: ingestion is fully automatic, polling only during the guild's raid windows
so the bot isn't hitting the WCL API the rest of the week. Edit RAID_DAYS/RAID_START/RAID_END
by hand when the raid schedule changes for a new season.

Within a raid window the poll interval itself adapts to avoid burning WCL API points on
ticks that are unlikely to find anything new: slow (PRE_LIVE_POLL_INTERVAL) until a live
report is detected, fast (LIVE_POLL_INTERVAL) while one's live and no pull has just landed,
and slow again for a quiet period (POST_PULL_QUIET_INTERVAL) right after a pull is ingested,
since another pull finishing within a minute of the last is very unlikely. A report only counts
as "live" if its `endTime` was updated recently (LIVE_REPORT_STALE_AFTER), so an already-finished
report still sitting in the poll's one-day lookback window doesn't keep it at the tight interval
all night.

The poll is short-circuited entirely by the WCL_INGESTION_ENABLED env var (default true): set it
false on whichever instance (usually local, while prod is live) shouldn't be hitting the WCL API,
so a local dev bot and the prod bot never double up polling/ingesting the same guild's reports.
The nightly `sync_boss_example_phases` call in bot/cogs/sync_kills.py is deliberately NOT gated by
that flag, since it's one cheap query per boss rather than a live poll, and prod is normally the
instance with this flag off.

Ingestion is incremental: a live-logged report grows fight-by-fight through the night, so every
poll re-checks the fight list and only fetches/stores newly-finished pulls, never re-ingesting a
whole report. Trash/filler segments (`encounterID == 0`) are filtered out: only real boss pulls
are stored. `difficulty` is stored as a name (DIFFICULTY_NAMES below: LFR/Normal/Heroic/Mythic),
not WCL's raw numeric code.

A report's `title`/`zone_name`/`owner_name` are re-checked on every poll, not just captured once
at first sight: a report that's still live when first polled has no zone yet, so WCL only
classifies it once logging is further along. The same re-check also catches the "boss reset" case,
where a pull briefly looked like a real attempt (non-zero `encounterID`) at poll time and then got
reclassified as filler once the report finalized. Previously-stored fights WCL now considers
filler are deleted (with their child rows, see delete_fights) and `pull_number` is renumbered to
stay contiguous -- /logs/'s Prev/Next pull buttons rely on that contiguity.

_poll must never let an unhandled exception escape its coroutine: discord.ext.tasks permanently
stops a loop on one, silently ending ingestion for the rest of the raid night. This is a real
production incident, not a hypothetical -- a WCL masterData quirk on a brand-new live report
crashed the loop with no recovery until the bot was manually restarted -- so it catches all
exceptions, not just httpx.HTTPError.

Raw WCL events are stored in FightRawEvents separately from the computed Fight.analysis, so
analysis logic (bot/wcl_analysis.py, bot/tracked_abilities.py) can be changed and reapplied to
already-ingested fights with no WCL API calls; see Fight.analysis and
bot/wcl_reanalyze.py:reanalyze_fights() (which processes one fight per session, see its
module docstring for why). scripts/backfill_damage_ability_names.py processes rows in batches of
BATCH_SIZE, each batch in its own session committed before the next is fetched, rather than
loading the entire table into one session: holding every row's raw JSON blobs in memory at once
on a full history scales into the multi-GB range and was getting OOM-killed on the VPS.

FightAbilityUsage (the /logs/bosses/ consistency view's data) is written right after each poll's
new pulls are committed (bot/wcl_reanalyze.py:write_ability_usage), not only by the nightly
reanalyze, so a raid night shows up there as it's logged. It runs as a separate step after the
commit, with any failure logged and swallowed, so it can never lose an ingested pull: the nightly
reanalyze rewrites every fight's usage anyway and fills in anything missed.

Defensive cooldown talent-gating uses TalentNode (Blizzard Game Data API talent-tree node id ->
ability name, refreshed weekly via bot/wcl_talents.py:sync_talent_nodes(), folded into the daily
1am sync loop in bot/cogs/sync_kills.py) cross-referenced against each player's
`combatantInfo.talentTree` node ids from fetch_player_details(): a cooldown gated behind a talent
node is only flagged "available but unused" if the player actually has that talent. That same
sync_talent_nodes() call also populates AbilityCooldownExport from each talent node's
`spell_tooltip.cooldown` field -- static Blizzard game data covering every class/spec's
talent-tree cooldowns without needing to log into (or own) a character of that class, unlike the
RenegadesExport addon, which remains useful only as a supplement for base/innate abilities that
aren't part of the modern talent tree at all.
"""

import logging
from collections import defaultdict
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
from discord.ext import commands, tasks
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from bot.config import settings
from bot.tracked_abilities import defensive_buffs_filter_expression
from bot.wcl_analysis import (
    BROODLING_NAME,
    COILED_ALTAR_GHOST_SPAWN_ABILITY_ID,
    DEATH_WINDOW_MS,
    ROUSE_THE_BROOD_ABILITY_ID,
    analyze_fight,
    broodling_position_events,
    distinct_ability_names,
    distinct_death_only_ability_names,
)
from bot.wcl_client import (
    ReportArchivedError,
    fetch_player_details,
    fetch_recent_reports,
    fetch_report_events,
    fetch_report_fights,
    get_token,
)
from bot.wcl_buffs import capture_buff_tables, missing_buffs_for_fight
from bot.wcl_positions import capture_position_window
from bot.wcl_reanalyze import write_ability_usage
from bot.wcl_talents import load_talent_node_names, player_talents_from_details
from shared.database import AsyncSessionLocal
from shared.models import (
    Boss,
    CastAbilityName,
    Fight,
    FightAbilityUsage,
    FightPositionCapture,
    FightRawEvents,
    RequiredBuffGroup,
    TrackedAbility,
    WarcraftLogsReport,
)

log = logging.getLogger(__name__)

LONDON = ZoneInfo("Europe/London")
# Monday only matters at the start of a season; left enabled year-round since an idle poll on a
# non-raid Monday just finds nothing and costs one cheap API call.
RAID_DAYS = {0, 2, 3}  # Monday, Wednesday, Thursday
RAID_START = time(
    19, 0
)  # 30 min before pulls start, since logging is usually on before raid
RAID_END = time(23, 0)  # raid ends 22:30; never overtimes by more than ~15 min
POST_RAID_BUFFER = timedelta(hours=1)  # catch the log finishing upload after raid ends

# Confirmed against this guild's zone via reportData.report.zone.difficulties; consistent with
# WCL's standard retail raid difficulty IDs.
DIFFICULTY_NAMES = {1: "LFR", 3: "Normal", 4: "Heroic", 5: "Mythic"}

LIVE_REPORT_STALE_AFTER = timedelta(minutes=20)

# A real raid night never produces anywhere near this many pulls in one report. Guards against
# WCL merging two people's simultaneous live-logging into one report with an inflated/duplicated
# fight list (confirmed against a live incident: one such report reached 459 fights and blew
# ingestion's memory usage up to ~2.6GB, repeatedly OOM-killing the bot). Reports over this size
# are marked ignored instead of processed.
MAX_REPORT_FIGHTS = 60

# Adaptive polling cadence for Logs._poll (see below): fast only while a report is actually
# live, slow before one's been seen and for a quiet period right after a pull lands, since a
# next pull finishing within a minute of the last is very unlikely.
PRE_LIVE_POLL_INTERVAL = timedelta(seconds=60)
LIVE_POLL_INTERVAL = timedelta(seconds=5)
POST_PULL_QUIET_INTERVAL = timedelta(seconds=60)


async def _upsert_cast_ability_names(session: AsyncSession, casts: list[dict]) -> None:
    """Keeps `CastAbilityName` (see its own docstring) up to date incrementally as each fight is
    ingested, rather than needing a periodic rescan of the whole history: a name's ability_id/
    icon never changes once first seen, so a later fight re-casting the same ability is a no-op.
    """
    names = distinct_ability_names(casts)
    if not names:
        return
    stmt = insert(CastAbilityName).values(
        [
            {"name": n["name"], "ability_id": n["ability_id"], "icon": n["icon"]}
            for n in names
        ]
    )
    stmt = stmt.on_conflict_do_nothing(index_elements=["name"])
    await session.execute(stmt)


async def delete_fights(session: AsyncSession, fight_ids: list[int]) -> None:
    """Deletes these fights plus every child row referencing them, without committing.

    None of the child FKs to fights.id cascade at the database level, so each child table has
    to be cleared here first or Postgres rejects the Fight delete. A new table with a
    fight_id FK needs adding here too.
    """
    for child in (FightRawEvents, FightAbilityUsage, FightPositionCapture):
        await session.execute(delete(child).where(child.fight_id.in_(fight_ids)))
    await session.execute(delete(Fight).where(Fight.id.in_(fight_ids)))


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


def _ghost_spawn_points(events: list[dict], fight_start: int) -> list[dict]:
    """FightRawEvents.coiled_altar_ghost_spawns for one pull: each ghost spawn cast trimmed to
    its fight-relative timestamp, ghost identity and position.
    """
    return [
        {
            "timestamp": e["timestamp"],
            "sourceID": e.get("sourceID"),
            "sourceInstance": e.get("sourceInstance"),
            "x": e["x"],
            "y": e["y"],
        }
        for e in _relative_to_fight_start(events, fight_start)
        if "x" in e
    ]


def _group_by_fight(events: list[dict]) -> dict[int, list[dict]]:
    grouped: dict[int, list[dict]] = defaultdict(list)
    for event in events:
        grouped[event["fight"]].append(event)
    return grouped


def _dedupe_real_fights(fights: list[dict]) -> list[dict]:
    """Collapse WCL's own real-pull duplicates: two clients live-logging to the same combat
    log file (see the double-account incident this was added for) makes WCL replay every past
    real pull as an extra "wipe" entry each time a new one lands, always with the same
    encounterID and a startTime/endTime within a couple ms of the original (the two clients'
    clock/network jitter on the same real pull) -- genuinely separate attempts on the same
    boss are always at least tens of seconds apart, so bucketing to the nearest second is a
    safe way to tell the two apart. Within a duplicate group, the true kill/wipe outcome is
    whichever copy has kill=True if any does (the replay copies are always kill=False even for
    a pull that was actually a kill), otherwise the earliest-seen (lowest id) copy.
    """
    groups: dict[tuple[int, int, int], list[dict]] = defaultdict(list)
    for f in fights:
        key = (f["encounterID"], f["startTime"] // 1000, f["endTime"] // 1000)
        groups[key].append(f)
    deduped = []
    for group in groups.values():
        kills = [f for f in group if f.get("kill")]
        deduped.append(kills[0] if kills else min(group, key=lambda f: f["id"]))
    return deduped


def _stale_fights(
    code: str, stored: list[Fight], wcl_fights: list[dict]
) -> list[Fight]:
    """Stored fights WCL no longer lists as a real boss pull (the boss-reset case).

    Refuses the cleanup outright when more than one stored fight would go stale and that's
    every one of them: a boss reset reclassifies one pull, never a whole report's worth at
    once. Confirmed in production (report pw47WQ8XmZLc1FNy, 2026-10-14) that a single live-poll
    response can list none of a report's pulls as encounters, which wiped all 7 stored pulls
    until the next poll re-ingested them; /logs/<report>/latest 404'd in between.
    """
    current_by_id = {f["id"]: f for f in wcl_fights}
    stale = [
        f
        for f in stored
        if not current_by_id.get(f.wcl_fight_id, {}).get("encounterID")
    ]
    if len(stale) > 1 and len(stale) == len(stored):
        log.warning(
            "Report %s: WCL lists none of its %d stored pulls as encounters, "
            "skipping stale-fight cleanup this poll",
            code,
            len(stored),
        )
        return []
    if stale:
        log.warning(
            "Report %s: removing %d pull(s) WCL now considers filler: wcl_fight_id %s",
            code,
            len(stale),
            [f.wcl_fight_id for f in stale],
        )
    return stale


def _annotate_ability_names(
    events: list[dict], ability_lookup: dict[int, dict[str, str | None]]
) -> list[dict]:
    """Resolve abilityGameID/killingAbilityGameID/extraAbilityGameID to names/icons via the
    report's ability list. extraAbilityGameID is WCL's own field name on an Interrupts event for
    the cast that got cut short (as opposed to abilityGameID, the interrupt spell used).
    """
    annotated = []
    for event in events:
        event = dict(event)
        if "abilityGameID" in event:
            ability = ability_lookup.get(event["abilityGameID"], {})
            event["ability_name"] = ability.get("name")
            event["ability_icon"] = ability.get("icon")
        if "killingAbilityGameID" in event:
            killing_ability = ability_lookup.get(event["killingAbilityGameID"], {})
            event["killing_ability_name"] = killing_ability.get("name")
            event["killing_ability_icon"] = killing_ability.get("icon")
        if "extraAbilityGameID" in event:
            extra_ability = ability_lookup.get(event["extraAbilityGameID"], {})
            event["extra_ability_name"] = extra_ability.get("name")
            event["extra_ability_icon"] = extra_ability.get("icon")
        annotated.append(event)
    return annotated


async def fetch_broodling_position_events(
    client: httpx.AsyncClient,
    token: str,
    code: str,
    fight_start: int,
    fight_end: int,
    boss_casts: list[dict],
    interrupts: list[dict],
) -> list[dict]:
    """FightRawEvents.broodling_position_events for one pull, or [] (no WCL calls) unless the
    pull has a Rouse the Brood cast -- Mythic Twin Fangs only. boss_casts/interrupts are the
    pull's own already fight-relative lists; the result is fight-relative too.

    Fetched per fight, windowed from the first Rouse the Brood to the pull's end, rather than
    report-wide like the other event types: only Mythic Twin Fangs pulls need it, and
    Broodlings only exist inside that window. Filtered by target name, so it's only
    Broodling-targeted events either way (~5 WCL points per wave, confirmed against the live
    API).
    """
    rouse_times = [
        e["timestamp"]
        for e in boss_casts
        if e.get("abilityGameID") == ROUSE_THE_BROOD_ABILITY_ID
    ]
    if not rouse_times:
        return []
    window_start = fight_start + min(rouse_times)
    target_filter = f'target.name = "{BROODLING_NAME}"'
    damage = await fetch_report_events(
        client,
        token,
        code,
        "DamageDone",
        window_start,
        fight_end,
        filter_expression=target_filter,
        include_resources=True,
    )
    casts = await fetch_report_events(
        client,
        token,
        code,
        "Casts",
        window_start,
        fight_end,
        filter_expression=target_filter,
        include_resources=True,
    )
    return broodling_position_events(
        _relative_to_fight_start(damage, fight_start),
        _relative_to_fight_start(casts, fight_start),
        interrupts,
    )


async def _ingest_report_data(client: httpx.AsyncClient, token: str, code: str) -> bool:
    """Ingest a report, or pick up any fights finished since the last ingest.

    On raid nights the report exists on WCL from the moment live logging starts, with fights
    appended as each pull ends — so this can't be a one-shot "skip if report_code exists"
    ingest, or a poll partway through raid would permanently miss the rest of the night. Safe
    to call repeatedly: only newly-finished fights (by wcl_fight_id) are ever fetched/inserted.

    A report the super admin has deleted via the web UI is marked `ignored` rather than removed
    outright, so it's not re-ingested by a later poll that still finds it within the lookback
    window; checked before spending a WCL API call on it.

    Returns whether any new fights were actually ingested, so the poller can slow down right
    after a pull lands (see `Logs._poll`).

    Split into three phases so a slow/heavy report doesn't sit inside one long-held DB
    transaction: phase 1 (below) does only the DB reads/writes needed to know what's new and
    commits immediately; the report-wide event fetches (the highest-volume, multi-page WCL
    calls, and the ones a bloated report inflates most) run with no session open at all; phase
    3 reopens a session for the per-fight processing and writes. Confirmed against a live
    incident where the previous single-session version sat "idle in transaction" for minutes
    while paginating events, blocking unrelated queries (e.g. the admin UI marking a report
    ignored) on the same row.
    """
    async with AsyncSessionLocal() as session:
        if await session.scalar(
            select(WarcraftLogsReport.ignored).where(
                WarcraftLogsReport.report_code == code
            )
        ):
            return False

    report = await fetch_report_fights(client, token, code)
    if report is None:
        return False

    # A brand-new live report can have masterData not yet populated (null rather than an
    # empty list) on the poll that first discovers it, same underlying cause as title/zone
    # not being classified yet: treat as empty and pick it up fully on the next poll.
    actors = report["masterData"]["actors"] or []
    ability_lookup = {
        a["gameID"]: {"name": a["name"], "icon": a.get("icon")}
        for a in report["masterData"]["abilities"] or []
    }
    report_end_dt = datetime.fromtimestamp(report["endTime"] / 1000, tz=timezone.utc)

    # Phase 1: figure out what's new, and persist report metadata/stale-fight cleanup
    # immediately rather than only at the very end of a (potentially aborted) ingest.
    async with AsyncSessionLocal() as session:
        db_report = await session.scalar(
            select(WarcraftLogsReport).where(WarcraftLogsReport.report_code == code)
        )
        is_new_report = db_report is None
        if is_new_report:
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
            try:
                await session.flush()
            except IntegrityError:
                # A concurrent call (e.g. a rushed double-submit of the manual import form in
                # web/routers/logs.py, or an overlapping raid-night poll) already won the race
                # to insert this report: bail out and let that call finish the ingestion
                # rather than duplicating its work or crashing with a raw 500.
                await session.rollback()
                return False
            existing_fights: list[Fight] = []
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
            existing_fight_ids = {f.wcl_fight_id for f in existing_fights}

        # A live report has no zone yet on the poll that first discovers it; WCL only
        # classifies title/zone once logging is underway, so re-check on every poll rather
        # than only capturing these at creation.
        db_report.title = report["title"]
        db_report.zone_name = report["zone"]["name"] if report.get("zone") else None
        db_report.owner_name = report["owner"]["name"] if report.get("owner") else None

        deduped_real_fights = _dedupe_real_fights(
            [f for f in report["fights"] if f.get("encounterID")]
        )
        if len(deduped_real_fights) > MAX_REPORT_FIGHTS:
            db_report.ignored = True
            await session.commit()
            log.warning(
                "Ignoring report %s: %d real fights (after dedup) exceeds "
                "MAX_REPORT_FIGHTS=%d",
                code,
                len(deduped_real_fights),
                MAX_REPORT_FIGHTS,
            )
            return False

        stale_ids: set[int] = set()
        if not is_new_report:
            # A live pull can carry a real (non-zero) encounterID at the moment we first poll
            # it, then get reclassified as filler by WCL once the report is finalized — this is
            # the boss-reset case, where a pull starts and is instantly reset. Re-check
            # previously-stored fights against the current fights list on every poll and drop
            # any WCL now considers filler, renumbering pull_number so the rest stay contiguous.
            #
            # The actual delete + renumber is deferred to phase 3 below, committed together with
            # the new fights in a single transaction, rather than done (and committed) here: a
            # separate commit here would leave the report visibly missing pulls — to any
            # concurrent web request — for as long as phase 2's WCL event fetches take, since
            # nothing replaces the deleted pulls until phase 3 finishes.
            stale = _stale_fights(code, existing_fights, report["fights"])
            if stale:
                stale_ids = {f.id for f in stale}
                existing_fights = [f for f in existing_fights if f.id not in stale_ids]
                existing_fight_ids = {f.wcl_fight_id for f in existing_fights}

        # encounterID == 0 marks filler/trash segments (travel, non-boss pulls between
        # encounters) rather than an actual boss pull — never store those, and deduped_real_fights
        # has already collapsed any WCL replay duplicates (see _dedupe_real_fights) out of the
        # real ones.
        new_fights = [
            f for f in deduped_real_fights if f["id"] not in existing_fight_ids
        ]
        tracked_abilities = [
            {
                "name": r.name,
                "wow_class": r.wow_class,
                "kind": r.kind,
                "cooldown_seconds": r.cooldown_seconds,
                "ability_id": r.ability_id,
                "icon": r.icon,
            }
            for r in await session.scalars(select(TrackedAbility))
        ]
        pull_number_start = len(existing_fight_ids) + 1
        await session.commit()

    if not new_fights:
        # Nothing will replace the stale pulls this poll, so there's no "gap" to avoid here --
        # apply the cleanup computed above immediately rather than leaving it stranded (phase 3,
        # which normally applies it, is only reached when there are new fights to write).
        if stale_ids:
            async with AsyncSessionLocal() as session:
                await delete_fights(session, stale_ids)
                remaining_fights = list(
                    await session.scalars(
                        select(Fight)
                        .join(WarcraftLogsReport)
                        .where(WarcraftLogsReport.report_code == code)
                        .order_by(Fight.pull_number)
                    )
                )
                for i, f in enumerate(remaining_fights, start=1):
                    f.pull_number = i
                await session.commit()
        return False

    # Phase 2: the report-wide event fetches, with no DB session open — these are the
    # highest-volume, multi-page WCL calls (a report with an inflated fight list inflates
    # these proportionally), and the ones most worth keeping out of an open transaction.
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
                client,
                token,
                code,
                "DamageTaken",
                events_start,
                report["endTime"],
                include_resources=True,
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
                filter_expression=defensive_buffs_filter_expression(tracked_abilities),
            )
        )
        # hostilityType="Friendlies" scopes to debuffs applied to players (rather than
        # players' own debuffs on the boss): confirmed ~10k events/report against the
        # live API, small enough to fetch unfiltered by ability name (unlike Buffs, there's
        # no fixed small vocabulary to filter by here). Further filtered below to
        # NPC-sourced entries only, dropping self-inflicted player debuffs (e.g. talent
        # procs) that aren't boss mechanics.
        debuffs_raw = await fetch_report_events(
            client,
            token,
            code,
            "Debuffs",
            events_start,
            report["endTime"],
            hostility_type="Friendlies",
        )
        # Midnight Falls' Dawn Crystal holder marker: empty for every other boss, cheap
        # (filtered by ability name) to always fetch rather than gating by boss name.
        # Self-sourced (the holder applies it to themself), so unlike debuffs_raw below this
        # is NOT restricted to NPC-sourced entries. See FightRawEvents.dawn_crystal_debuffs
        # for what this feeds.
        dawn_crystal_by_fight = _group_by_fight(
            await fetch_report_events(
                client,
                token,
                code,
                "Debuffs",
                events_start,
                report["endTime"],
                filter_expression='ability.name = "Glimmering"',
                hostility_type="Friendlies",
            )
        )
        # Twin Fangs' Spawn of Vexhul adds casting Corrosive Spit: empty for every other boss.
        # hostilityType="Enemies" (unlike every other fetch above) since the source here is the
        # NPC casting, not a player -- see FightRawEvents.corrosive_spit_casts for why this is
        # needed alongside the damage_taken hit itself.
        corrosive_spit_by_fight = _group_by_fight(
            await fetch_report_events(
                client,
                token,
                code,
                "Casts",
                events_start,
                report["endTime"],
                filter_expression='ability.name = "Corrosive Spit"',
                hostility_type="Enemies",
            )
        )
        # Every cast on the "Enemies" side, unfiltered by ability or actor (boss units and adds
        # alike, though also some Environment-sourced noise -- filtered out below once actor
        # types are in hand): feeds the consistency view's "boss timers" (see
        # FightRawEvents.boss_casts). Costs ~20 WCL API points/report (confirmed against the
        # live API) -- real per-report fetch cost, unlike the free-to-derive avoidable-damage/
        # heal-absorb overlay above.
        boss_casts_raw = await fetch_report_events(
            client,
            token,
            code,
            "Casts",
            events_start,
            report["endTime"],
            hostility_type="Enemies",
        )
        # Entombed Sentinels' Vitriolic Stasis self-buff, one per Sentinel, up on each of them
        # for the whole intermission: empty for every other boss. hostilityType="Enemies" since
        # the buff's target is the boss itself (a self-buff), same convention as Corrosive Spit
        # above. Folded into boss_casts_by_fight below rather than given its own column -- see
        # FightRawEvents.boss_casts.
        entombed_vitriolic_stasis_raw = await fetch_report_events(
            client,
            token,
            code,
            "Buffs",
            events_start,
            report["endTime"],
            filter_expression='ability.name = "Vitriolic Stasis"',
            hostility_type="Enemies",
        )
        # Every interrupt landed on an enemy cast, unfiltered by ability/actor -- boss-agnostic,
        # like boss_casts_raw above. hostilityType scopes an Interrupts event by its *source*
        # (the interrupting actor), the opposite convention from Debuffs/Casts above: confirmed
        # against the live API that "Friendlies" (not "Enemies") is what returns a player
        # interrupting a boss cast. See FightRawEvents.interrupts for the schema and why "time
        # remaining" isn't derivable from this data.
        interrupts_raw = await fetch_report_events(
            client,
            token,
            code,
            "Interrupts",
            events_start,
            report["endTime"],
            hostility_type="Friendlies",
        )
        # The Coiled Altar's Unnerving Fixation ghosts spawning: empty for every other boss.
        # includeResources is what attaches the casting ghost's own x/y -- see
        # FightRawEvents.coiled_altar_ghost_spawns for why spawn is the only position we get.
        ghost_spawns_by_fight = _group_by_fight(
            await fetch_report_events(
                client,
                token,
                code,
                "Casts",
                events_start,
                report["endTime"],
                filter_expression=(
                    f"ability.id = {COILED_ALTAR_GHOST_SPAWN_ABILITY_ID}"
                ),
                include_resources=True,
                hostility_type="Enemies",
            )
        )
    except ReportArchivedError:
        log.warning(
            "Skipping archived report %s (needs subscriber /user API access)", code
        )
        return False

    talent_node_names = await load_talent_node_names()
    talent_gated_names = set(talent_node_names.values())
    actor_name_by_id = {a["id"]: a["name"] for a in actors}
    # WCL actor type "Pet" covers player-owned pets/totems/summons: only "NPC" is an
    # actual boss/add, confirmed against the live API (a naive `!= "Player"` filter
    # incorrectly let pet-attributed self-debuffs like Bloodlust's Temporal Displacement
    # through as if they were boss mechanics).
    npc_source_ids = {a["id"] for a in actors if a.get("type") == "NPC"}
    debuffs_by_fight = _group_by_fight(
        [e for e in debuffs_raw if e.get("sourceID") in npc_source_ids]
    )
    # npc_source_ids alone isn't enough to isolate real boss/add casts: WCL's masterData
    # includes a synthetic "Environment" pseudo-actor (id -1) typed as `NPC`/`subType: "Boss"`
    # (confirmed against a live report), the same sourceID -1 bucket real unattributed boss
    # ground-effect mechanics (pools, wells, fumes, ...) use -- so an Environment-sourced event
    # can't be told apart from a real boss mechanic by actor type/id alone (see
    # SELF_INFLICTED_ABILITY_IDS above, which works around the equivalent damage-event case for
    # a short hardcoded list). The remaining player-self-effect exclusion (e.g. a Death Knight's
    # own Anti-Magic Zone periodically re-ticking under sourceID -1) is applied per-fight below
    # by name, once ability names are resolved: the periodic zone-tick's own abilityGameID isn't
    # the same id as the player's actual cast (confirmed against a live report: 145629 vs
    # TrackedAbility's 51052 for Anti-Magic Zone), so it can't be excluded by id here.
    boss_casts_by_fight = _group_by_fight(
        [e for e in boss_casts_raw if e.get("sourceID") in npc_source_ids]
        + [
            e
            for e in entombed_vitriolic_stasis_raw
            if e.get("sourceID") in npc_source_ids
        ]
    )
    # No source/target actor-type filtering here (unlike boss_casts_by_fight above): the
    # interrupter (sourceID) is a player, not an NPC, and hostility_type="Enemies" on the fetch
    # itself already scopes to interrupts whose target (the cut-short cast) is on the enemy side.
    interrupts_by_fight = _group_by_fight(interrupts_raw)

    # Phase 3: per-fight processing and writes. Each fight still makes its own lighter,
    # non-paginated WCL calls (player details, scoped healing, buff tables, position capture)
    # interleaved with the DB writes below, since position capture needs each Fight's real id
    # — unlike phase 2's report-wide fetches, these are bounded by real per-fight event volume,
    # not by how bloated the report's fight list is.
    async with AsyncSessionLocal() as session:
        db_report = await session.scalar(
            select(WarcraftLogsReport).where(WarcraftLogsReport.report_code == code)
        )
        # Stale-fight cleanup computed in phase 1 above is applied here, in the same
        # transaction as the new-fight inserts below, so the two commit together: readers never
        # see the report with the stale pulls gone but their replacements not yet written.
        if stale_ids:
            await delete_fights(session, stale_ids)
            remaining_fights = list(
                await session.scalars(
                    select(Fight)
                    .where(Fight.report_id == db_report.id)
                    .order_by(Fight.pull_number)
                )
            )
            for i, f in enumerate(remaining_fights, start=1):
                f.pull_number = i
            await session.flush()
        tracked_ability_rows = list(await session.scalars(select(TrackedAbility)))
        tracked_abilities = [
            {
                "name": r.name,
                "wow_class": r.wow_class,
                "kind": r.kind,
                "cooldown_seconds": r.cooldown_seconds,
                "ability_id": r.ability_id,
                "icon": r.icon,
            }
            for r in tracked_ability_rows
        ]
        tracked_by_name = {a["name"]: a for a in tracked_abilities}
        tracked_rows_by_name = {r.name: r for r in tracked_ability_rows}
        buff_groups = [
            {
                "label": g.label,
                "ability_ids": g.ability_ids,
                "boss_id": g.boss_id,
                "tier_id": g.tier_id,
            }
            for g in await session.scalars(select(RequiredBuffGroup))
        ]

        boss_cache: dict[str, Boss | None] = {}

        async def _boss_for(boss_name: str) -> Boss | None:
            # Fight.boss_name is a plain string captured from WCL, with no FK to Boss --
            # matched case-insensitively, same convention as web/routers/logs.py.
            key = boss_name.lower()
            if key not in boss_cache:
                boss_cache[key] = await session.scalar(
                    select(Boss)
                    .where(func.lower(Boss.name) == key)
                    .options(selectinload(Boss.position_windows))
                )
            return boss_cache[key]

        async def _windows_for_boss(boss_name: str) -> list:
            boss = await _boss_for(boss_name)
            return boss.position_windows if boss else []

        ingested_fight_ids: list[int] = []
        pull_number = pull_number_start
        for fight in new_fights:
            fight_start = fight["startTime"]
            fight_end = fight["endTime"]
            raw_fight_deaths = deaths_by_fight.get(fight["id"], [])
            deaths = _annotate_ability_names(
                _relative_to_fight_start(raw_fight_deaths, fight_start), ability_lookup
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
            # Self-heal any tracked ability's icon from this fight's own casts the first time
            # it's actually cast, so later pulls where nobody uses it still show an icon (a
            # per-fight ability_icon_lookup only sees that fight's own events). Mutates the
            # dicts already referenced by `tracked_abilities` in place, so it also takes effect
            # immediately for the rest of this ingestion pass, not just future polls.
            for cast in casts:
                name = cast.get("ability_name")
                icon = cast.get("ability_icon")
                entry = tracked_by_name.get(name)
                if entry and icon and entry["icon"] is None:
                    entry["ability_id"] = cast.get("abilityGameID")
                    entry["icon"] = icon
                    row = tracked_rows_by_name[name]
                    row.ability_id = cast.get("abilityGameID")
                    row.icon = icon
            buffs = _annotate_ability_names(
                _relative_to_fight_start(
                    buffs_by_fight.get(fight["id"], []), fight_start
                ),
                ability_lookup,
            )
            debuffs = _annotate_ability_names(
                _relative_to_fight_start(
                    debuffs_by_fight.get(fight["id"], []), fight_start
                ),
                ability_lookup,
            )
            # Already filtered to exactly "Glimmering" by the query above, so annotated directly
            # rather than via ability_lookup.
            dawn_crystal_debuffs = [
                {**e, "ability_name": "Glimmering"}
                for e in _relative_to_fight_start(
                    dawn_crystal_by_fight.get(fight["id"], []), fight_start
                )
            ]
            # Already filtered to exactly "Corrosive Spit" by the query above, so annotated
            # directly rather than via ability_lookup.
            corrosive_spit_casts = [
                {**e, "ability_name": "Corrosive Spit"}
                for e in _relative_to_fight_start(
                    corrosive_spit_by_fight.get(fight["id"], []), fight_start
                )
            ]
            # source_name (the casting NPC's own name, e.g. "The Twin Fangs" or an add's name)
            # is resolved here rather than left to display/analysis time, since actor_name_by_id
            # covers every actor type (unlike `actors`/actor_lookup elsewhere, which is built
            # from playerDetails and so only ever has the raid roster) but isn't itself stored
            # anywhere -- baking it in keeps FightRawEvents.boss_casts self-contained.
            boss_casts = [
                {**e, "source_name": actor_name_by_id.get(e.get("sourceID"))}
                for e in _annotate_ability_names(
                    _relative_to_fight_start(
                        boss_casts_by_fight.get(fight["id"], []), fight_start
                    ),
                    ability_lookup,
                )
                # A boss/add would essentially never share the exact display name of an
                # officer-tracked player cooldown: drops the sourceID -1 ("Environment")
                # player-self-effect case noted above (e.g. Anti-Magic Zone re-ticking) while
                # keeping real Environment-sourced boss mechanics.
                if e.get("ability_name") not in tracked_by_name
            ]
            interrupts = _annotate_ability_names(
                _relative_to_fight_start(
                    interrupts_by_fight.get(fight["id"], []), fight_start
                ),
                ability_lookup,
            )
            broodling_positions = await fetch_broodling_position_events(
                client, token, code, fight_start, fight_end, boss_casts, interrupts
            )
            # Fetched per-fight rather than batched with the other event types above: an
            # unfiltered whole-report Healing query is 1M+ events (confirmed against the live
            # API), and even filtering by "everyone who died anywhere in the report" barely
            # helps on a multi-wipe raid night since most of the roster dies eventually.
            # Scoping to just this fight's dying players and their death windows keeps it
            # bounded to what the timeline can actually use.
            healing = []
            died_names = {
                actor_name_by_id[d["targetID"]]
                for d in raw_fight_deaths
                if d["targetID"] in actor_name_by_id
            }
            if died_names:
                heal_window_start = (
                    min(d["timestamp"] for d in raw_fight_deaths) - DEATH_WINDOW_MS
                )
                heal_window_end = max(d["timestamp"] for d in raw_fight_deaths)
                names_expr = ", ".join(f'"{n}"' for n in sorted(died_names))
                healing = _annotate_ability_names(
                    _relative_to_fight_start(
                        await fetch_report_events(
                            client,
                            token,
                            code,
                            "Healing",
                            heal_window_start,
                            heal_window_end,
                            include_resources=True,
                            filter_expression=f"target.name in ({names_expr})",
                        ),
                        fight_start,
                    ),
                    ability_lookup,
                )
            # Per-fight, not per-report: gear/talents can change between pulls during
            # progression (reforges, gem/enchant swaps, talent respecs) — cheap enough
            # (~3 points flat) to capture accurately rather than assume a static loadout.
            player_details = await fetch_player_details(
                client, token, code, fight_start, fight_end
            )
            player_talents = player_talents_from_details(
                player_details, talent_node_names
            )
            analysis = analyze_fight(
                actors,
                deaths,
                damage_taken,
                casts,
                buffs,
                talent_gated_names,
                player_talents,
                healing,
                tracked_abilities,
            )
            # WCL includes filler entries (e.g. unfinished trash pulls) with no name/difficulty/
            # kill status; fall back to sane defaults rather than erroring.
            boss_name = fight.get("name") or "Unknown"
            boss = await _boss_for(boss_name)
            # Captured now, not lazily on first /logs/ Buffs tab view, so opening it never makes
            # a live WCL call: same "compute after the pull, not on navigation" pattern as
            # position capture below. Unfiltered by ability id (see FightRawEvents.buff_tables),
            # so this doubles as the source data reanalyze later recomputes buff_check from
            # whenever a RequiredBuffGroup is added/edited/deleted, with no further WCL calls.
            buff_tables = await capture_buff_tables(
                client, token, code, fight["id"], player_details
            )
            buff_check = missing_buffs_for_fight(
                boss.id if boss else None,
                boss.tier_id if boss else None,
                buff_tables,
                player_details,
                buff_groups,
            )
            new_fight = Fight(
                report_id=db_report.id,
                wcl_fight_id=fight["id"],
                boss_name=boss_name,
                difficulty=DIFFICULTY_NAMES.get(
                    fight["difficulty"], str(fight["difficulty"])
                )
                if fight.get("difficulty") is not None
                else "",
                pull_number=pull_number,
                kill=bool(fight.get("kill")),
                duration_ms=fight_end - fight_start,
                fight_percentage=fight.get("fightPercentage"),
                analysis=analysis,
                buff_check={"groups": buff_check},
            )
            session.add(new_fight)
            await session.flush()
            ingested_fight_ids.append(new_fight.id)
            session.add(
                FightRawEvents(
                    fight_id=new_fight.id,
                    deaths=deaths,
                    damage_taken=damage_taken,
                    casts=casts,
                    buffs=buffs,
                    healing=healing,
                    player_details=player_details,
                    damage_ability_names=distinct_ability_names(
                        damage_taken,
                        exclude_self_sourced=True,
                        allowed_source_ids=npc_source_ids,
                    ),
                    debuff_ability_names=distinct_ability_names(debuffs),
                    death_only_ability_names=distinct_death_only_ability_names(
                        deaths, damage_taken
                    ),
                    debuffs=debuffs,
                    dawn_crystal_debuffs=dawn_crystal_debuffs,
                    corrosive_spit_casts=corrosive_spit_casts,
                    buff_tables=buff_tables,
                    boss_casts=boss_casts,
                    boss_cast_ability_names=distinct_ability_names(boss_casts),
                    interrupts=interrupts,
                    broodling_position_events=broodling_positions,
                    coiled_altar_ghost_spawns=_ghost_spawn_points(
                        ghost_spawns_by_fight.get(fight["id"], []), fight_start
                    ),
                )
            )
            await _upsert_cast_ability_names(session, casts)

            # Captured now rather than lazily on first /logs/ view, so opening a pull's
            # Positions tab never makes a live WCL call: same "compute after the pull, not on
            # navigation" pattern as everything else on Fight/FightRawEvents. phaseTransitions
            # comes from the bulk fetch_report_fights call already made above, so a boss with
            # multiple windows doesn't refetch it once per window.
            phase_transitions = fight.get("phaseTransitions") or []
            for window in await _windows_for_boss(new_fight.boss_name):
                capture = await capture_position_window(
                    client,
                    token,
                    code,
                    fight["id"],
                    new_fight.id,
                    player_details,
                    window,
                    phase_transitions=phase_transitions,
                )
                if capture is not None:
                    session.add(capture)
                    if window.bounding_box is None:
                        window.bounding_box = capture.bounding_box

            pull_number += 1

        await session.commit()

    try:
        await write_ability_usage(ingested_fight_ids)
    except Exception:
        # Deliberately broad: the pulls above are already committed, and nothing in this
        # optional follow-up step may break the poll. The nightly reanalyze fills it in.
        log.exception("Writing FightAbilityUsage failed for report %s", code)

    log.info(
        "Ingested %d new fight(s) from report %s (%s)",
        len(new_fights),
        code,
        report["title"],
    )
    return True


async def ingest_report(code: str) -> None:
    """Ingest a single report by code. Safe to call directly for manual/one-off ingestion."""
    token = await get_token()
    async with httpx.AsyncClient(timeout=60) as client:
        await _ingest_report_data(client, token, code)


async def poll_new_reports() -> tuple[bool, bool]:
    """Find and ingest reports from the last day.

    Deliberately uses a fixed lookback rather than a cursor derived from our own stored
    end_time: a report grows throughout raid night, so its (fixed) startTime would fall
    further and further behind our last-seen end_time as fights are appended, and a
    cursor built from end_time would silently stop matching it. Listing reports is cheap
    (metadata only, no event cost), so a generous fixed window costs nothing extra —
    _ingest_report_data already skips reports/fights it has already seen.

    Returns (report_is_live, new_fights_ingested), so Logs._poll can adapt its interval.
    A report only counts as "live" if its endTime was updated recently: otherwise an
    already-finished report still sitting in the one-day lookback window would keep the
    poller at the tight in-raid interval all night even after logging has stopped.
    """
    token = await get_token()
    async with httpx.AsyncClient(timeout=60) as client:
        since_ms = int(
            (datetime.now(tz=timezone.utc) - timedelta(days=1)).timestamp() * 1000
        )
        reports = await fetch_recent_reports(
            client, token, settings.warcraftlogs_guild_id, since_ms
        )
        now = datetime.now(tz=timezone.utc)
        report_is_live = any(
            now - datetime.fromtimestamp(r["endTime"] / 1000, tz=timezone.utc)
            < LIVE_REPORT_STALE_AFTER
            for r in reports
        )
        new_fights_ingested = False
        for report in reports:
            if await _ingest_report_data(client, token, report["code"]):
                new_fights_ingested = True
        return report_is_live, new_fights_ingested


class Logs(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        # Actual polling cadence is self-throttled via these two fields rather than the
        # loop's own tick (kept at a fixed 10s below, which costs nothing since most ticks
        # just check the clock and return): see _poll.
        self._next_poll_at: datetime | None = None
        self._report_live = False
        self._poll.start()

    def cog_unload(self) -> None:
        self._poll.cancel()

    @tasks.loop(seconds=10)
    async def _poll(self) -> None:
        if not settings.wcl_ingestion_enabled:
            return
        now = datetime.now(tz=LONDON)
        if not _is_raid_polling_time(now):
            # Reset so the next raid window starts back at the slow pre-live cadence,
            # rather than resuming wherever last night's window left off.
            self._next_poll_at = None
            self._report_live = False
            return
        if self._next_poll_at is not None and now < self._next_poll_at:
            return
        try:
            report_live, new_fights = await poll_new_reports()
        except Exception:
            # An unhandled exception here stops discord.ext.tasks' loop permanently, silently
            # ending ingestion for the rest of the raid night: confirmed against a live
            # incident (a WCL masterData quirk crashed the loop mid-raid). Log and keep polling
            # rather than let one bad report take down the whole night.
            log.exception("Warcraft Logs poll failed")
            self._next_poll_at = None
            return
        self._report_live = self._report_live or report_live
        if new_fights:
            interval = POST_PULL_QUIET_INTERVAL
        elif self._report_live:
            interval = LIVE_POLL_INTERVAL
        else:
            interval = PRE_LIVE_POLL_INTERVAL
        self._next_poll_at = now + interval

    @_poll.before_loop
    async def _before_poll(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Logs(bot))
