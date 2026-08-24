"""Recompute Fight.analysis (and Fight.buff_check) for every already-ingested fight from stored
FightRawEvents.

Shared by scripts/reanalyze_fights.py (manual CLI run) and the setup web UI (auto-triggered
whenever a TrackedAbility or RequiredBuffGroup is added/edited/deleted, so officers see the
change applied to past pulls immediately rather than only to future ingests). No Warcraft Logs
API calls.
"""

import asyncio
import logging
import sys
from collections import defaultdict
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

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
    RequiredBuffGroup,
    Tier,
    TrackedAbility,
)
from shared.season_resolution import current_season

log = logging.getLogger(__name__)

BATCH_SIZE = 10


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


async def reanalyze_all_fights(current_season_only: bool = False) -> tuple[int, int]:
    """Returns (updated, skipped) fight counts.

    `current_season_only=True` scopes `fight_ids` to whichever season is "current" (see
    `shared/season_resolution.py:current_season`) instead of the whole ingested history --
    used for the setup web UI's auto-triggered reanalyze (TrackedAbility/RequiredBuffGroup
    add/edit/delete), since a past season's pulls are effectively done and rarely revisited, and
    reprocessing the whole history on every officer edit only gets slower as more raid nights are
    ingested. `Fight` has no FK to `Boss`/`Tier` (see `shared/models.py`), so scoping joins
    through a boss-name match the same way `web/routers/logs.py:logs_index`/`bosses_index`
    already do; a fight whose boss doesn't resolve to any known `Boss` row (still mid-poll, or
    its boss was since deleted from Settings) is always included rather than silently dropped,
    same reasoning as those routes. The nightly full sync (`bot/cogs/sync_kills.py`) and
    `/admin/`'s manual "Sync ... reanalyze" button both keep the default (whole history), so
    every pull still gets a full pass periodically and after a real code change.
    """
    talent_node_names = await load_talent_node_names()
    talent_gated_names = set(talent_node_names.values())

    async with AsyncSessionLocal() as session:
        fight_query = select(Fight.id)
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
                    or_(
                        Fight.id.in_(matching_fights),
                        Fight.id.not_in(known_fights),
                    )
                )
        fight_ids = list(await session.scalars(fight_query))

        tracked_rows = list(await session.scalars(select(TrackedAbility)))
        for row in tracked_rows:
            if row.icon is None:
                row.ability_id, row.icon = await lookup_ability(session, row.name)
        tracked_abilities = [
            {
                "name": r.name,
                "wow_class": r.wow_class,
                "kind": r.kind,
                "cooldown_seconds": r.cooldown_seconds,
                "ability_id": r.ability_id,
                "icon": r.icon,
            }
            for r in tracked_rows
        ]
        boss_by_name = {
            name.lower(): (boss_id, tier_id)
            for boss_id, name, tier_id in await session.execute(
                select(Boss.id, Boss.name, Boss.tier_id)
            )
        }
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
        buff_groups = [
            {
                "label": g.label,
                "ability_ids": g.ability_ids,
                "boss_id": g.boss_id,
                "tier_id": g.tier_id,
            }
            for g in await session.scalars(select(RequiredBuffGroup))
        ]
        await session.commit()

    skipped = 0
    updated = 0
    # One batch per session/commit rather than loading every fight's raw_events (deaths,
    # damage_taken, casts, buffs, ...) into a single session at once: committing and closing
    # the session after each batch lets its memory be reclaimed before the next batch is fetched.
    for start in range(0, len(fight_ids), BATCH_SIZE):
        batch_ids = fight_ids[start : start + BATCH_SIZE]
        async with AsyncSessionLocal() as session:
            fights = list(
                await session.scalars(
                    select(Fight)
                    .where(Fight.id.in_(batch_ids))
                    .options(
                        selectinload(Fight.raw_events),
                        selectinload(Fight.ability_usage),
                    )
                )
            )
            for fight in fights:
                if fight.raw_events is None:
                    skipped += 1
                    continue

                actors = actors_from_player_details(fight.raw_events.player_details)
                player_talents = player_talents_from_details(
                    fight.raw_events.player_details, talent_node_names
                )
                fight.analysis = analyze_fight(
                    actors=actors,
                    deaths=fight.raw_events.deaths,
                    damage_taken=fight.raw_events.damage_taken,
                    casts=fight.raw_events.casts,
                    buffs=fight.raw_events.buffs,
                    talent_gated_names=talent_gated_names,
                    player_talents=player_talents,
                    healing=fight.raw_events.healing,
                    tracked_abilities=tracked_abilities,
                )

                boss_id, tier_id = boss_by_name.get(
                    fight.boss_name.lower(), (None, None)
                )

                usage = fight_ability_usage(
                    actors,
                    fight.raw_events.casts,
                    tracked_abilities,
                    set(CONSISTENCY_KINDS),
                    deaths=fight.raw_events.deaths,
                )
                usage.extend(
                    boss_ability_usage_entries(
                        actors,
                        fight.raw_events.damage_taken,
                        fight.raw_events.debuffs,
                        flagged_by_boss_id.get(boss_id, []),
                    )
                )
                usage.extend(boss_cast_usage_entries(fight.raw_events.boss_casts))
                if fight.ability_usage is None:
                    fight.ability_usage = FightAbilityUsage(
                        fight_id=fight.id, usage=usage
                    )
                else:
                    fight.ability_usage.usage = usage

                # Only recomputed for pulls that already have buff_tables captured (ingested
                # after that started, or already lazy-fetched once via a Buffs tab view): older
                # pulls with none yet are left alone here, same "skip, don't fetch" policy as
                # everything else in this function -- see web/routers/logs.py's fallback capture
                # for how those eventually get backfilled, on demand rather than in bulk here.
                if fight.raw_events.buff_tables:
                    fight.buff_check = {
                        "groups": missing_buffs_for_fight(
                            boss_id,
                            tier_id,
                            fight.raw_events.buff_tables,
                            fight.raw_events.player_details,
                            buff_groups,
                        )
                    }

                updated += 1

            await session.commit()

    return updated, skipped


async def spawn_reanalyze_subprocess(current_season_only: bool = False) -> None:
    """Runs scripts/reanalyze_fights.py (which just calls reanalyze_all_fights()) in a separate
    OS process, for use as a FastAPI background task instead of calling reanalyze_all_fights()
    directly in-process.

    analyze_fight() is pure CPU-bound Python with no `await` inside its per-fight loop, so
    running it in-process on the web server's event loop blocks every other request (including
    the redirect the same officer's browser follows right after the triggering add/edit/delete)
    for the whole pass: worse the more pulls are ingested, and worse still if several edits
    queue up back-to-back passes. A subprocess has its own event loop and GIL, so it can't starve
    the web server no matter how long it runs.

    `current_season_only` is passed through as a `--current-season-only` CLI flag -- see
    `reanalyze_all_fights`'s own docstring for what it scopes.
    """
    args = ["scripts/reanalyze_fights.py"]
    if current_season_only:
        args.append("--current-season-only")
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    if process.returncode != 0:
        log.error(
            "reanalyze_fights.py exited %s: %s",
            process.returncode,
            stderr.decode(errors="replace").strip(),
        )
    elif stdout:
        log.info(stdout.decode(errors="replace").strip())
