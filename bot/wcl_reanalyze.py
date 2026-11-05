"""Recompute Fight.analysis, Fight.buff_check and FightAbilityUsage for already-ingested fights
from stored FightRawEvents. No Warcraft Logs API calls.

Shared by scripts/reanalyze_fights.py (manual CLI run, and the subprocess the web UI spawns, see
spawn_reanalyze_subprocess), the nightly sync in bot/cogs/sync_kills.py, and ingestion itself
(write_ability_usage, right after a new pull is committed).

Memory: fights are processed one per session, loading only the FightRawEvents columns the
analysis actually reads. A heavy progression pull stores up to ~90MB of raw JSON text, which
balloons to several hundred MB once parsed into Python dicts, so the earlier "BATCH_SIZE fights
per session" approach bounded the fight count but not the bytes: a batch of 10 heavy pulls from
one raid night peaked in the multi-GB range (confirmed 2026-11-05 by per-batch RSS logging: >1GB
locally, 2.1GB and over an hour of swapping on the VPS, starving other containers). Per-fight
sessions cap the peak at the single largest pull.
"""

import asyncio
import logging
import sys
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only, selectinload

from bot.tracked_abilities import (
    CONSISTENCY_KINDS,
    lookup_exported_ability_id,
    lookup_exported_icon,
)
from bot.wcl_analysis import (
    actors_from_player_details,
    analyze_fight,
    boss_ability_usage_entries,
    boss_cast_usage_entries,
    fight_ability_usage,
)
from bot.wcl_buffs import missing_buffs_for_fight
from bot.wcl_talents import load_talent_node_names, player_talents_from_details
from shared.database import AsyncSessionLocal
from shared.models import (
    Boss,
    BossFlaggedAbility,
    CastAbilityName,
    Fight,
    FightAbilityUsage,
    FightRawEvents,
    RequiredBuffGroup,
    Tier,
    TrackedAbility,
)
from shared.season_resolution import current_season

log = logging.getLogger(__name__)

PROGRESS_EVERY = 25

USAGE_COLUMNS = (
    FightRawEvents.player_details,
    FightRawEvents.casts,
    FightRawEvents.deaths,
    FightRawEvents.damage_taken,
    FightRawEvents.debuffs,
    FightRawEvents.boss_casts,
)
ANALYSIS_COLUMNS = (
    *USAGE_COLUMNS,
    FightRawEvents.buffs,
    FightRawEvents.healing,
    FightRawEvents.buff_tables,
)


@dataclass
class ReanalyzeContext:
    """Officer-configured inputs shared by every fight in one reanalyze pass, loaded once."""

    talent_node_names: dict[int, str]
    tracked_abilities: list[dict[str, Any]]
    boss_by_name: dict[str, tuple[int, int]]
    flagged_by_boss_id: dict[int, list[dict[str, Any]]]
    buff_groups: list[dict[str, Any]]

    def boss_ids(self, boss_name: str) -> tuple[int | None, int | None]:
        """(boss_id, tier_id) for a Fight.boss_name, case-insensitive; Fight has no FK to Boss."""
        return self.boss_by_name.get(boss_name.lower(), (None, None))


async def lookup_ability(
    session: AsyncSession, name: str
) -> tuple[int | None, str | None]:
    """Ability id/icon for `name` from our own ingested Casts events, if it's ever been cast
    in a logged pull. Global across every report we've ingested, not just one: so a
    tracked ability added before anyone had used it gets picked up here the first time they do.

    Reads `CastAbilityName`, a small global name -> (ability_id, icon) index kept up to date at
    ingest time, rather than live-scanning `FightRawEvents.casts` with `jsonb_array_elements`
    (confirmed ~2-3s for a name that's never been cast, since Postgres has to scan the whole
    table before concluding no match -- see `CastAbilityName`'s own docstring).

    Falls back to AbilityCooldownExport (populated by the RenegadesExport addon upload and the
    nightly Blizzard talent-cooldown sync, see bot.wcl_talents.sync_talent_nodes) when it's
    never been cast in a log yet, so a Wowhead link: and, if the talent sync found one, an
    icon: resolve immediately instead of waiting for one.
    """
    row = await session.get(CastAbilityName, name)
    if row:
        return row.ability_id, row.icon
    return await lookup_exported_ability_id(session, name), await lookup_exported_icon(
        session, name
    )


async def load_context(session: AsyncSession) -> ReanalyzeContext:
    """Loads the shared inputs, self-healing any TrackedAbility still missing an icon via
    lookup_ability (the caller commits that).
    """
    tracked_rows = list(await session.scalars(select(TrackedAbility)))
    for row in tracked_rows:
        if row.icon is None:
            row.ability_id, row.icon = await lookup_ability(session, row.name)
    flagged_by_boss_id: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in await session.scalars(select(BossFlaggedAbility)):
        flagged_by_boss_id[row.boss_id].append(
            {
                "name": row.name,
                "kind": row.kind,
                "ability_id": row.ability_id,
                "icon": row.icon,
            }
        )
    return ReanalyzeContext(
        talent_node_names=await load_talent_node_names(),
        tracked_abilities=[
            {
                "name": r.name,
                "wow_class": r.wow_class,
                "kind": r.kind,
                "cooldown_seconds": r.cooldown_seconds,
                "ability_id": r.ability_id,
                "icon": r.icon,
            }
            for r in tracked_rows
        ],
        boss_by_name={
            name.lower(): (boss_id, tier_id)
            for boss_id, name, tier_id in await session.execute(
                select(Boss.id, Boss.name, Boss.tier_id)
            )
        },
        flagged_by_boss_id=flagged_by_boss_id,
        buff_groups=[
            {
                "label": g.label,
                "ability_ids": g.ability_ids,
                "boss_id": g.boss_id,
                "tier_id": g.tier_id,
            }
            for g in await session.scalars(select(RequiredBuffGroup))
        ],
    )


async def _scoped_fight_ids(
    session: AsyncSession, current_season_only: bool, report_id: int | None
) -> list[int]:
    """Fight ids to reanalyze. See reanalyze_fights for what each scope means."""
    fight_query = select(Fight.id).order_by(Fight.id)
    if report_id is not None:
        fight_query = fight_query.where(Fight.report_id == report_id)
    if current_season_only:
        season = await current_season(session)
        if season is not None:
            matching_fights = (
                select(Fight.id)
                .join(Boss, func.lower(Boss.name) == func.lower(Fight.boss_name))
                .join(Tier, Boss.tier_id == Tier.id)
                .where(Tier.season_id == season.id)
            )
            known_fights = select(Fight.id).join(
                Boss, func.lower(Boss.name) == func.lower(Fight.boss_name)
            )
            fight_query = fight_query.where(
                or_(Fight.id.in_(matching_fights), Fight.id.not_in(known_fights))
            )
    return list(await session.scalars(fight_query))


async def _load_fight(
    session: AsyncSession, fight_id: int, raw_columns: tuple[Any, ...]
) -> Fight | None:
    """The fight with only `raw_columns` of its FightRawEvents loaded (plus its existing
    FightAbilityUsage), or None if it was deleted since its id was listed. Fight.analysis itself
    isn't loaded either, since it's only ever overwritten here.
    """
    return await session.scalar(
        select(Fight)
        .where(Fight.id == fight_id)
        .options(
            load_only(Fight.id, Fight.boss_name),
            selectinload(Fight.raw_events).load_only(*raw_columns),
            selectinload(Fight.ability_usage),
        )
    )


def _set_ability_usage(fight: Fight, ctx: ReanalyzeContext) -> None:
    """Recomputes and stores the fight's FightAbilityUsage. Expects USAGE_COLUMNS loaded."""
    raw = fight.raw_events
    actors = actors_from_player_details(raw.player_details)
    boss_id, _ = ctx.boss_ids(fight.boss_name)
    usage = fight_ability_usage(
        actors,
        raw.casts,
        ctx.tracked_abilities,
        set(CONSISTENCY_KINDS),
        deaths=raw.deaths,
    )
    usage.extend(
        boss_ability_usage_entries(
            actors,
            raw.damage_taken,
            raw.debuffs,
            ctx.flagged_by_boss_id.get(boss_id, []) if boss_id is not None else [],
        )
    )
    usage.extend(boss_cast_usage_entries(raw.boss_casts))
    if fight.ability_usage is None:
        fight.ability_usage = FightAbilityUsage(fight_id=fight.id, usage=usage)
    else:
        fight.ability_usage.usage = usage


def _reanalyze_fight(fight: Fight, ctx: ReanalyzeContext) -> None:
    """Recomputes analysis, ability usage and buff_check. Expects ANALYSIS_COLUMNS loaded."""
    raw = fight.raw_events
    fight.analysis = analyze_fight(
        actors=actors_from_player_details(raw.player_details),
        deaths=raw.deaths,
        damage_taken=raw.damage_taken,
        casts=raw.casts,
        buffs=raw.buffs,
        talent_gated_names=set(ctx.talent_node_names.values()),
        player_talents=player_talents_from_details(
            raw.player_details, ctx.talent_node_names
        ),
        healing=raw.healing,
        tracked_abilities=ctx.tracked_abilities,
    )
    _set_ability_usage(fight, ctx)
    # Only recomputed for pulls that already have buff_tables captured (ingested after that
    # started, or already lazy-fetched once via a Buffs tab view): older pulls with none yet are
    # left alone here, same "skip, don't fetch" policy as everything else in this module -- see
    # web/routers/logs.py's fallback capture for how those eventually get backfilled.
    if raw.buff_tables:
        boss_id, tier_id = ctx.boss_ids(fight.boss_name)
        fight.buff_check = {
            "groups": missing_buffs_for_fight(
                boss_id, tier_id, raw.buff_tables, raw.player_details, ctx.buff_groups
            )
        }


async def reanalyze_fights(
    current_season_only: bool = False, report_id: int | None = None
) -> tuple[int, int]:
    """Returns (updated, skipped) fight counts; skipped = no FightRawEvents, or deleted mid-run.

    With no arguments, the whole ingested history: the nightly sync (bot/cogs/sync_kills.py)
    and /admin/'s "Reanalyze fights" button, so every pull gets a full pass periodically and
    after a real code change.

    `report_id` scopes to one WarcraftLogsReport: /admin/'s per-report option, for checking an
    analysis change against one raid night without waiting on the whole history.

    `current_season_only=True` scopes to whichever season is "current" (see
    `shared/season_resolution.py:current_season`) -- used for the setup web UI's auto-triggered
    reanalyze (TrackedAbility/RequiredBuffGroup add/edit/delete), since a past season's pulls are
    effectively done and rarely revisited. `Fight` has no FK to `Boss`/`Tier`, so scoping joins
    through a boss-name match the same way `web/routers/logs.py:logs_index`/`bosses_index`
    already do; a fight whose boss doesn't resolve to any known `Boss` row (still mid-poll, or
    its boss was since deleted from Settings) is always included rather than silently dropped.
    """
    async with AsyncSessionLocal() as session:
        fight_ids = await _scoped_fight_ids(session, current_season_only, report_id)
        ctx = await load_context(session)
        await session.commit()

    updated = skipped = 0
    for done, fight_id in enumerate(fight_ids, start=1):
        async with AsyncSessionLocal() as session:
            fight = await _load_fight(session, fight_id, ANALYSIS_COLUMNS)
            if fight is None or fight.raw_events is None:
                skipped += 1
            else:
                _reanalyze_fight(fight, ctx)
                await session.commit()
                updated += 1
        if done % PROGRESS_EVERY == 0:
            log.info("Fight reanalysis progress: %d/%d", done, len(fight_ids))
    return updated, skipped


async def write_ability_usage(fight_ids: list[int]) -> None:
    """Writes FightAbilityUsage for just-ingested fights, so /logs/bosses/'s consistency view
    shows a raid night as it's logged rather than only after the nightly reanalyze. Called by
    bot/cogs/logs.py after the pull itself is committed, as a separate step so a failure here
    can never lose the ingested pull.
    """
    if not fight_ids:
        return
    async with AsyncSessionLocal() as session:
        ctx = await load_context(session)
        for fight_id in fight_ids:
            fight = await _load_fight(session, fight_id, USAGE_COLUMNS)
            if fight is not None and fight.raw_events is not None:
                _set_ability_usage(fight, ctx)
        await session.commit()


async def spawn_reanalyze_subprocess(
    current_season_only: bool = False, report_id: int | None = None
) -> None:
    """Runs scripts/reanalyze_fights.py (which just calls reanalyze_fights()) in a separate
    OS process, for use as a FastAPI background task instead of calling reanalyze_fights()
    directly in-process.

    analyze_fight() is pure CPU-bound Python with no `await` inside its per-fight loop, so
    running it in-process on the web server's event loop blocks every other request (including
    the redirect the same officer's browser follows right after the triggering add/edit/delete)
    for the whole pass. A subprocess has its own event loop and GIL, so it can't starve the web
    server no matter how long it runs.

    stdout/stderr are inherited rather than piped, so the script's progress and final summary
    lines go straight to the web container's own `docker logs` as they happen. The web app
    never configures logging, so anything logged here below WARNING would be silently dropped
    (which made a long full-history run look like it had done nothing).
    """
    args = ["scripts/reanalyze_fights.py"]
    if current_season_only:
        args.append("--current-season-only")
    if report_id is not None:
        args.extend(["--report-id", str(report_id)])
    process = await asyncio.create_subprocess_exec(sys.executable, *args)
    returncode = await process.wait()
    if returncode != 0:
        log.error("reanalyze_fights.py %s exited %s", " ".join(args[1:]), returncode)
