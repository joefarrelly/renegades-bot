#!/usr/bin/env python3
"""
One-off backfill of FightRawEvents.broodling_position_events onto already-ingested Mythic Twin
Fangs pulls.

Usage (from inside the bot container):
    python scripts/backfill_broodling_positions.py

Only pulls whose stored boss_casts already have a Rouse the Brood cast are touched (so pulls
ingested before boss_casts existed are skipped: run scripts/backfill_boss_casts.py first if those
matter), and each costs two small target-name-filtered WCL fetches (~5 points per Broodling
wave, see bot/cogs/logs.py:fetch_broodling_position_events). twin_fangs_broodling_waves() is
computed live per request, so nothing on Fight.analysis needs recomputing. Archived reports are
skipped, same as the live poller. Safe to interrupt and re-run: each pull is always overwritten
from scratch.
"""

import asyncio
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402
from sqlalchemy import select  # noqa: E402
from sqlalchemy.orm import selectinload  # noqa: E402

from bot.cogs.logs import fetch_broodling_position_events  # noqa: E402
from bot.wcl_analysis import ROUSE_THE_BROOD_ABILITY_ID  # noqa: E402
from bot.wcl_client import (  # noqa: E402
    ReportArchivedError,
    fetch_rate_limit,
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


async def _fights_by_report() -> dict[str, list[Fight]]:
    async with AsyncSessionLocal() as session:
        rows = await session.execute(
            select(Fight, WarcraftLogsReport.report_code)
            .join(WarcraftLogsReport, WarcraftLogsReport.id == Fight.report_id)
            .where(
                WarcraftLogsReport.ignored.is_(False),
                Fight.difficulty == "Mythic",
                Fight.boss_name.ilike("%twin fangs%"),
            )
            .options(selectinload(Fight.raw_events))
        )
    grouped: dict[str, list[Fight]] = defaultdict(list)
    for fight, code in rows:
        if fight.raw_events and any(
            e.get("abilityGameID") == ROUSE_THE_BROOD_ABILITY_ID
            for e in fight.raw_events.boss_casts
        ):
            grouped[code].append(fight)
    return grouped


async def _backfill_report(
    client: httpx.AsyncClient, token: str, code: str, fights: list[Fight]
) -> int:
    try:
        report = await fetch_report_fights(client, token, code)
    except ReportArchivedError:
        print(f"  Skipping archived report {code}")
        return 0
    if report is None:
        return 0
    wcl_fights = {f["id"]: f for f in report["fights"]}

    updated = 0
    async with AsyncSessionLocal() as session:
        for fight in fights:
            wcl_fight = wcl_fights.get(fight.wcl_fight_id)
            if wcl_fight is None:
                continue
            try:
                events = await fetch_broodling_position_events(
                    client,
                    token,
                    code,
                    wcl_fight["startTime"],
                    wcl_fight["endTime"],
                    fight.raw_events.boss_casts,
                    fight.raw_events.interrupts,
                )
            except ReportArchivedError:
                print(f"  Skipping archived report {code}")
                return updated
            raw = await session.get(FightRawEvents, fight.raw_events.id)
            raw.broodling_position_events = events
            updated += 1
        await session.commit()
    return updated


async def backfill() -> None:
    fights_by_report = await _fights_by_report()
    token = await get_token()
    last_token_refresh = time.monotonic()
    total_updated = 0
    async with httpx.AsyncClient(timeout=120) as client:
        for i, (code, fights) in enumerate(fights_by_report.items(), start=1):
            if time.monotonic() - last_token_refresh > TOKEN_REFRESH_INTERVAL_S:
                token = await get_token()
                last_token_refresh = time.monotonic()
            await _wait_for_rate_limit(client, token)
            updated = await _backfill_report(client, token, code, fights)
            total_updated += updated
            print(f"  [{i}/{len(fights_by_report)}] {code}: {updated} fight(s) updated")

    print(f"\nBackfill complete. {total_updated} fight(s) updated.")


if __name__ == "__main__":
    asyncio.run(backfill())
