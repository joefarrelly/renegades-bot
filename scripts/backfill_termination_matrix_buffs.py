#!/usr/bin/env python3
"""
One-off backfill of FightRawEvents.termination_matrix_buffs/_casts/_interrupts onto
already-ingested fights.

Usage (from inside the bot container):
    python scripts/backfill_termination_matrix_buffs.py

Added after these fights were first ingested, so the raw events behind the Summary tab's
Terminate wave/marker/kick-count context aren't on disk yet for older pulls -- re-fetches the
Buffs/Casts/Interrupts queries (all filtered to Terminate, so cheap even for reports that have
nothing to do with Midnight Falls) per report, then recomputes Fight.analysis for every fight
already stored. Archived reports are skipped, same as the live poller. Safe to interrupt and
re-run: each report is independent and always overwritten from scratch.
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
    TERMINATE_ABILITY_ID,
    _group_by_fight,
    _relative_to_fight_start,
)
from bot.wcl_analysis import analyze_fight  # noqa: E402
from bot.wcl_client import (  # noqa: E402
    ReportArchivedError,
    fetch_rate_limit,
    fetch_report_events,
    fetch_report_fights,
    get_token,
)
from bot.tracked_abilities import load_tracked_abilities  # noqa: E402
from bot.wcl_talents import load_talent_node_names, player_talents_from_details  # noqa: E402
from shared.database import AsyncSessionLocal  # noqa: E402
from shared.models import Fight, FightRawEvents, WarcraftLogsReport  # noqa: E402

RATE_LIMIT_SAFETY_MARGIN = 0.9
TOKEN_REFRESH_INTERVAL_S = 50 * 60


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
    report = await fetch_report_fights(client, token, db_report.report_code)
    if report is None:
        return 0

    actors = report["masterData"]["actors"]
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
        buffs_raw = await fetch_report_events(
            client,
            token,
            db_report.report_code,
            "Buffs",
            events_start,
            report["endTime"],
            filter_expression='ability.name = "Terminate"',
            hostility_type="Enemies",
        )
        casts_raw = await fetch_report_events(
            client,
            token,
            db_report.report_code,
            "Casts",
            events_start,
            report["endTime"],
            filter_expression='ability.name = "Terminate"',
            hostility_type="Enemies",
        )
        interrupts_raw = [
            e
            for e in await fetch_report_events(
                client,
                token,
                db_report.report_code,
                "Interrupts",
                events_start,
                report["endTime"],
            )
            if e.get("extraAbilityGameID") == TERMINATE_ABILITY_ID
        ]
    except ReportArchivedError:
        print(f"  Skipping archived report {db_report.report_code}")
        return 0

    buffs_by_fight = _group_by_fight(buffs_raw)
    casts_by_fight = _group_by_fight(casts_raw)
    interrupts_by_fight = _group_by_fight(interrupts_raw)

    async with AsyncSessionLocal() as session:
        updated = 0
        for fight in fights:
            fight_start = fights_by_wcl_id[fight.wcl_fight_id]["startTime"]
            fight_buffs = _relative_to_fight_start(
                buffs_by_fight.get(fight.wcl_fight_id, []), fight_start
            )
            fight_casts = _relative_to_fight_start(
                casts_by_fight.get(fight.wcl_fight_id, []), fight_start
            )
            fight_interrupts = _relative_to_fight_start(
                interrupts_by_fight.get(fight.wcl_fight_id, []), fight_start
            )

            player_talents = player_talents_from_details(
                fight.raw_events.player_details, talent_node_names
            )

            raw = await session.get(FightRawEvents, fight.raw_events.id)
            raw.termination_matrix_buffs = fight_buffs
            raw.termination_matrix_casts = fight_casts
            raw.termination_matrix_interrupts = fight_interrupts

            db_fight = await session.get(Fight, fight.id)
            db_fight.analysis = analyze_fight(
                actors,
                raw.deaths,
                raw.damage_taken,
                raw.casts,
                raw.buffs,
                talent_gated_names,
                player_talents,
                raw.healing,
                tracked_abilities,
                fight_buffs,
                fight_casts,
                fight_interrupts,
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
                f"  [{i}/{len(reports)}] {report.report_code}: {updated} fight(s) updated"
            )

    print(f"\nBackfill complete. {total_updated} fight(s) updated.")


if __name__ == "__main__":
    asyncio.run(backfill())
