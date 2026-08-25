#!/usr/bin/env python3
"""
One-off backfill of FightRawEvents.interrupts onto already-ingested fights from the current
season only.

Usage (from inside the bot container):
    python scripts/backfill_interrupts.py

Scoped to the current season (see shared/season_resolution.py:current_season), not the whole
ingested history: WCL archives reports after ~4 weeks (see CLAUDE.md's Warcraft Logs integration
section), so older reports can't be backfilled regardless, and this fetch has a real WCL API cost
(~20 points/report unfiltered, confirmed against the live API) like the boss_casts fetch it
mirrors. Archived reports are skipped, same as the live poller. Safe to interrupt and re-run:
each report is independent and always overwritten from scratch.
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
from bot.wcl_client import (  # noqa: E402
    ReportArchivedError,
    fetch_rate_limit,
    fetch_report_events,
    fetch_report_fights,
    get_token,
)
from shared.database import AsyncSessionLocal  # noqa: E402
from shared.models import (  # noqa: E402
    Boss,
    Fight,
    FightRawEvents,
    Tier,
    WarcraftLogsReport,
)
from shared.season_resolution import current_season  # noqa: E402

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
) -> int:
    report = await fetch_report_fights(client, token, db_report.report_code)
    if report is None:
        return 0

    fights_by_wcl_id = {f["id"]: f for f in report["fights"]}
    ability_lookup = {
        a["gameID"]: {"name": a["name"], "icon": a.get("icon")}
        for a in report["masterData"]["abilities"] or []
    }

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
        # hostilityType scopes an Interrupts event by its *source* (the interrupting actor),
        # the opposite convention from Debuffs/Casts: confirmed against the live API that
        # "Friendlies" (not "Enemies") is what returns a player interrupting a boss cast --
        # same fix as bot/cogs/logs.py's live ingestion.
        interrupts_raw = await fetch_report_events(
            client,
            token,
            db_report.report_code,
            "Interrupts",
            events_start,
            report["endTime"],
            hostility_type="Friendlies",
        )
    except ReportArchivedError:
        print(f"  Skipping archived report {db_report.report_code}")
        return 0

    interrupts_by_fight = _group_by_fight(interrupts_raw)

    async with AsyncSessionLocal() as session:
        updated = 0
        for fight in fights:
            fight_start = fights_by_wcl_id[fight.wcl_fight_id]["startTime"]
            interrupts = _annotate_ability_names(
                _relative_to_fight_start(
                    interrupts_by_fight.get(fight.wcl_fight_id, []), fight_start
                ),
                ability_lookup,
            )

            raw = await session.get(FightRawEvents, fight.raw_events.id)
            raw.interrupts = interrupts
            updated += 1

        await session.commit()

    return updated


async def backfill() -> None:
    async with AsyncSessionLocal() as session:
        season = await current_season(session)
        if season is None:
            print("No current season resolved -- nothing to backfill.")
            return
        reports = list(
            await session.scalars(
                select(WarcraftLogsReport)
                .join(Fight, Fight.report_id == WarcraftLogsReport.id)
                .join(Boss, Boss.name == Fight.boss_name)
                .join(Tier, Tier.id == Boss.tier_id)
                .where(
                    WarcraftLogsReport.ignored.is_(False),
                    Tier.season_id == season.id,
                )
                .distinct()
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
