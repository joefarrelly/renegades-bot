#!/usr/bin/env python3
"""
One-off backfill of FightRawEvents.coiled_altar_ghost_spawns onto already-ingested fights.

Usage (from inside the bot container):
    python scripts/backfill_coiled_altar_ghost_spawns.py

Added after these fights were first ingested, so the ghost spawn positions behind the Mechanics
tab's ghost-collision "likely mover" verdict aren't on disk yet for older pulls: re-fetches just
this one Casts query (filtered to the ghost spawn ability id, hostilityType=Enemies) per report.
Only reports with a Mythic The Coiled Altar pull are touched -- the only pulls whose analysis
reads this column -- so the WCL point cost stays at one small query per affected report.
coiled_altar_ghost_movers() is computed live per request, so no Fight.analysis recompute is
needed. Archived reports are skipped, same as the live poller. Safe to interrupt and re-run: each
report is independent and always overwritten from scratch.
"""

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402
from sqlalchemy import select  # noqa: E402
from sqlalchemy.orm import selectinload  # noqa: E402

from bot.cogs.logs import _ghost_spawn_points, _group_by_fight  # noqa: E402
from bot.wcl_analysis import COILED_ALTAR_GHOST_SPAWN_ABILITY_ID  # noqa: E402
from bot.wcl_client import (  # noqa: E402
    ReportArchivedError,
    fetch_rate_limit,
    fetch_report_events,
    fetch_report_fights,
    get_token,
)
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
    client: httpx.AsyncClient, token: str, db_report: WarcraftLogsReport
) -> int:
    report = await fetch_report_fights(client, token, db_report.report_code)
    if report is None:
        return 0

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
        ghost_spawns_raw = await fetch_report_events(
            client,
            token,
            db_report.report_code,
            "Casts",
            events_start,
            report["endTime"],
            filter_expression=f"ability.id = {COILED_ALTAR_GHOST_SPAWN_ABILITY_ID}",
            include_resources=True,
            hostility_type="Enemies",
        )
    except ReportArchivedError:
        print(f"  Skipping archived report {db_report.report_code}")
        return 0

    ghost_spawns_by_fight = _group_by_fight(ghost_spawns_raw)

    async with AsyncSessionLocal() as session:
        updated = 0
        for fight in fights:
            fight_start = fights_by_wcl_id[fight.wcl_fight_id]["startTime"]
            raw = await session.get(FightRawEvents, fight.raw_events.id)
            raw.coiled_altar_ghost_spawns = _ghost_spawn_points(
                ghost_spawns_by_fight.get(fight.wcl_fight_id, []), fight_start
            )
            updated += 1

        await session.commit()

    return updated


async def backfill() -> None:
    async with AsyncSessionLocal() as session:
        reports = list(
            await session.scalars(
                select(WarcraftLogsReport)
                .where(WarcraftLogsReport.ignored.is_(False))
                .where(
                    WarcraftLogsReport.fights.any(
                        (Fight.boss_name == "The Coiled Altar")
                        & (Fight.difficulty == "Mythic")
                    )
                )
            )
        )

    token = await get_token()
    last_token_refresh = time.monotonic()
    total_updated = 0
    async with httpx.AsyncClient(timeout=120) as client:
        for i, report in enumerate(reports, start=1):
            if time.monotonic() - last_token_refresh > TOKEN_REFRESH_INTERVAL_S:
                token = await get_token()
                last_token_refresh = time.monotonic()
            await _wait_for_rate_limit(client, token)
            updated = await _backfill_report(client, token, report)
            total_updated += updated
            print(
                f"  [{i}/{len(reports)}] {report.report_code}: {updated} fight(s) updated"
            )

    print(f"\nBackfill complete. {total_updated} fight(s) updated.")


if __name__ == "__main__":
    asyncio.run(backfill())
