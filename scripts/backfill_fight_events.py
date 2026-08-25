#!/usr/bin/env python3
"""
One-off backfill of ability icons, player HP, and boss debuffs onto already-ingested fights.

Usage (from inside the bot container):
    python scripts/backfill_fight_events.py

Ability icons and player hitPoints/maxHitPoints (added to the DamageTaken query in
bot/cogs/logs.py via `includeResources`), and boss-applied Debuffs (added after these fights
were first ingested), are only captured at ingest time and can't be derived from raw events
already on disk: all require re-fetching each report's events from WCL. This re-runs the same
per-report Deaths/DamageTaken/Casts/Buffs/Debuffs queries _ingest_report_data uses, grouped
locally by fight, and overwrites FightRawEvents + recomputes Fight.analysis for every fight
already stored. Archived reports (past WCL's retention window) are skipped, same as the live
poller. Safe to interrupt and re-run: each report is independent and always overwritten from
scratch.
"""

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402
from sqlalchemy import select  # noqa: E402
from sqlalchemy.orm import selectinload  # noqa: E402

from bot.cogs.logs import (  # noqa: E402
    _annotate_ability_names,
    _group_by_fight,
    _relative_to_fight_start,
)
from bot.wcl_analysis import (  # noqa: E402
    DEATH_WINDOW_MS,
    analyze_fight,
    distinct_ability_names,
)
from bot.wcl_client import (  # noqa: E402
    ReportArchivedError,
    fetch_rate_limit,
    fetch_report_events,
    fetch_report_fights,
    get_token,
)
from bot.tracked_abilities import (  # noqa: E402
    defensive_buffs_filter_expression,
    load_tracked_abilities,
)
from bot.wcl_talents import load_talent_node_names, player_talents_from_details  # noqa: E402
from shared.database import AsyncSessionLocal  # noqa: E402
from shared.models import Fight, FightRawEvents, WarcraftLogsReport  # noqa: E402

RATE_LIMIT_SAFETY_MARGIN = (
    0.9  # pause once we've used this fraction of the hourly quota
)
TOKEN_REFRESH_INTERVAL_S = (
    50 * 60
)  # refresh well before a client-credentials token could expire


async def _wait_for_rate_limit(client: httpx.AsyncClient, token: str) -> None:
    limit = await fetch_rate_limit(client, token)
    used_fraction = limit["pointsSpentThisHour"] / limit["limitPerHour"]
    if used_fraction < RATE_LIMIT_SAFETY_MARGIN:
        return
    wait_seconds = limit["pointsResetIn"] + 5
    print(
        f"  Rate limit at {used_fraction:.0%}, sleeping {wait_seconds}s for quota reset..."
    )
    await asyncio.sleep(wait_seconds)


async def _backfill_report(
    client: httpx.AsyncClient,
    token: str,
    db_report: WarcraftLogsReport,
    talent_node_names: dict[int, str],
    talent_gated_names: set[str],
    tracked_abilities: list[dict],
) -> int:
    """Re-fetch and overwrite raw events for one report's already-stored fights."""
    report = await fetch_report_fights(client, token, db_report.report_code)
    if report is None:
        return 0

    actors = report["masterData"]["actors"]
    ability_lookup = {
        a["gameID"]: {"name": a["name"], "icon": a.get("icon")}
        for a in report["masterData"]["abilities"]
    }
    fights_by_wcl_id = {f["id"]: f for f in report["fights"]}

    async with AsyncSessionLocal() as session:
        stored_fights = list(
            await session.scalars(
                select(Fight)
                .where(Fight.report_id == db_report.id)
                .options(selectinload(Fight.raw_events))
            )
        )
    fights = [
        f for f in stored_fights if f.wcl_fight_id in fights_by_wcl_id and f.raw_events
    ]
    if not fights:
        return 0

    events_start = min(fights_by_wcl_id[f.wcl_fight_id]["startTime"] for f in fights)
    try:
        deaths = await fetch_report_events(
            client,
            token,
            db_report.report_code,
            "Deaths",
            events_start,
            report["endTime"],
        )
        damage = await fetch_report_events(
            client,
            token,
            db_report.report_code,
            "DamageTaken",
            events_start,
            report["endTime"],
            include_resources=True,
        )
        casts = await fetch_report_events(
            client,
            token,
            db_report.report_code,
            "Casts",
            events_start,
            report["endTime"],
        )
        buffs = await fetch_report_events(
            client,
            token,
            db_report.report_code,
            "Buffs",
            events_start,
            report["endTime"],
            filter_expression=defensive_buffs_filter_expression(tracked_abilities),
        )
        debuffs_raw = await fetch_report_events(
            client,
            token,
            db_report.report_code,
            "Debuffs",
            events_start,
            report["endTime"],
            hostility_type="Friendlies",
        )
    except ReportArchivedError:
        print(f"  Skipping archived report {db_report.report_code}")
        return 0

    deaths_by_fight = _group_by_fight(_annotate_ability_names(deaths, ability_lookup))
    damage_by_fight = _group_by_fight(_annotate_ability_names(damage, ability_lookup))
    casts_by_fight = _group_by_fight(_annotate_ability_names(casts, ability_lookup))
    buffs_by_fight = _group_by_fight(_annotate_ability_names(buffs, ability_lookup))
    actor_name_by_id = {a["id"]: a["name"] for a in actors}
    # WCL actor type "Pet" covers player-owned pets/totems/summons: only "NPC" is an actual
    # boss/add, see the matching comment in bot/cogs/logs.py.
    npc_source_ids = {a["id"] for a in actors if a.get("type") == "NPC"}
    debuffs_by_fight = _group_by_fight(
        _annotate_ability_names(
            [e for e in debuffs_raw if e.get("sourceID") in npc_source_ids],
            ability_lookup,
        )
    )

    async with AsyncSessionLocal() as session:
        updated = 0
        for fight in fights:
            fight_start = fights_by_wcl_id[fight.wcl_fight_id]["startTime"]
            raw_fight_deaths = deaths_by_fight.get(fight.wcl_fight_id, [])

            fight_deaths = _relative_to_fight_start(raw_fight_deaths, fight_start)
            fight_damage = _relative_to_fight_start(
                damage_by_fight.get(fight.wcl_fight_id, []), fight_start
            )
            fight_casts = _relative_to_fight_start(
                casts_by_fight.get(fight.wcl_fight_id, []), fight_start
            )
            fight_buffs = _relative_to_fight_start(
                buffs_by_fight.get(fight.wcl_fight_id, []), fight_start
            )
            fight_debuffs = _relative_to_fight_start(
                debuffs_by_fight.get(fight.wcl_fight_id, []), fight_start
            )

            # Per-fight, scoped to just the dying players' names and death windows: see the
            # same comment in bot/cogs/logs.py for why this can't be batched with the queries
            # above (unfiltered/report-wide Healing volume is unmanageable).
            fight_healing = []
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
                healing_events = await fetch_report_events(
                    client,
                    token,
                    db_report.report_code,
                    "Healing",
                    heal_window_start,
                    heal_window_end,
                    include_resources=True,
                    filter_expression=f"target.name in ({names_expr})",
                )
                fight_healing = _relative_to_fight_start(
                    _annotate_ability_names(healing_events, ability_lookup), fight_start
                )

            # Reuses player_details captured at original ingest rather than re-fetching, since
            # loadouts (and thus talent selections) are already accurately captured per-fight.
            player_talents = player_talents_from_details(
                fight.raw_events.player_details, talent_node_names
            )

            raw = await session.get(FightRawEvents, fight.raw_events.id)
            raw.deaths = fight_deaths
            raw.damage_taken = fight_damage
            raw.casts = fight_casts
            raw.buffs = fight_buffs
            raw.healing = fight_healing
            raw.debuffs = fight_debuffs
            raw.damage_ability_names = distinct_ability_names(
                fight_damage,
                exclude_self_sourced=True,
                allowed_source_ids=npc_source_ids,
            )
            raw.debuff_ability_names = distinct_ability_names(fight_debuffs)

            db_fight = await session.get(Fight, fight.id)
            db_fight.fight_percentage = fights_by_wcl_id[fight.wcl_fight_id].get(
                "fightPercentage"
            )
            db_fight.analysis = analyze_fight(
                actors,
                fight_deaths,
                fight_damage,
                fight_casts,
                fight_buffs,
                talent_gated_names,
                player_talents,
                fight_healing,
                tracked_abilities,
            )
            updated += 1

        await session.commit()

    return updated


async def backfill() -> None:
    talent_node_names = await load_talent_node_names()
    talent_gated_names = set(talent_node_names.values())

    async with AsyncSessionLocal() as session:
        reports = list(
            await session.scalars(
                select(WarcraftLogsReport).where(WarcraftLogsReport.ignored.is_(False))
            )
        )
        tracked_abilities = await load_tracked_abilities(session)

    if not reports:
        print("No ingested reports found.", flush=True)
        return

    print(f"Backfilling fight events for {len(reports)} report(s)...", flush=True)
    token = await get_token()
    last_token_refresh = time.monotonic()
    total_updated = 0
    async with httpx.AsyncClient(timeout=120) as client:
        for i, report in enumerate(reports, start=1):
            if time.monotonic() - last_token_refresh > TOKEN_REFRESH_INTERVAL_S:
                token = await get_token()
                last_token_refresh = time.monotonic()
            await _wait_for_rate_limit(client, token)
            updated = await _backfill_report(
                client,
                token,
                report,
                talent_node_names,
                talent_gated_names,
                tracked_abilities,
            )
            total_updated += updated
            print(
                f"  [{i}/{len(reports)}] {report.report_code}: {updated} fight(s) updated",
                flush=True,
            )

    print(f"\nBackfill complete. {total_updated} fight(s) updated.", flush=True)


if __name__ == "__main__":
    asyncio.run(backfill())
