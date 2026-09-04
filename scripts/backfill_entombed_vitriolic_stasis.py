#!/usr/bin/env python3
"""
One-off backfill of Entombed Sentinels' Vitriolic Stasis self-buff events onto already-ingested
fights' FightRawEvents.boss_casts.

Usage (from inside the bot container):
    python scripts/backfill_entombed_vitriolic_stasis.py

Added after these fights were first ingested, so entombed_sentinels_mark_violations' post-
intermission grace window (anchored on this buff's removebuff, see the comment above
ENTOMBED_VITRIOLIC_STASIS_BUFF_NAME in bot/wcl_analysis.py) has nothing to read on older pulls.
Re-fetches just this one Buffs query (filtered to ability.name="Vitriolic Stasis",
hostilityType=Enemies, so cheap even for reports that have nothing to do with Entombed
Sentinels) per report, and MERGES the result into the existing boss_casts list rather than
overwriting it (unlike scripts/backfill_corrosive_spit_casts.py's dedicated column, boss_casts
already holds real Casts data for every boss). Any previously-backfilled Vitriolic Stasis
entries are stripped first, so a re-run never double-appends. boss_cast_ability_names is
recomputed from the merged list so the new ability shows up in its cached index too.

entombed_sentinels_mark_violations() is computed live per request, not stored on Fight.analysis,
so no recompute of Fight.analysis is needed here. Archived reports are skipped, same as the live
poller. Safe to interrupt and re-run: each report is independent.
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
from bot.wcl_analysis import distinct_ability_names  # noqa: E402
from bot.wcl_client import (  # noqa: E402
    ReportArchivedError,
    fetch_rate_limit,
    fetch_report_events,
    fetch_report_fights,
    get_token,
)
from shared.database import AsyncSessionLocal  # noqa: E402
from shared.models import Fight, FightRawEvents, WarcraftLogsReport  # noqa: E402

VITRIOLIC_STASIS_NAME = "Vitriolic Stasis"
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
    actors = report["masterData"]["actors"] or []
    npc_source_ids = {a["id"] for a in actors if a.get("type") == "NPC"}
    actor_name_by_id = {a["id"]: a["name"] for a in actors}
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
        vitriolic_raw = await fetch_report_events(
            client,
            token,
            db_report.report_code,
            "Buffs",
            events_start,
            report["endTime"],
            filter_expression=f'ability.name = "{VITRIOLIC_STASIS_NAME}"',
            hostility_type="Enemies",
        )
    except ReportArchivedError:
        print(f"  Skipping archived report {db_report.report_code}")
        return 0

    vitriolic_by_fight = _group_by_fight(
        [e for e in vitriolic_raw if e.get("sourceID") in npc_source_ids]
    )
    if not vitriolic_by_fight:
        return 0

    async with AsyncSessionLocal() as session:
        updated = 0
        for fight in fights:
            fight_events = vitriolic_by_fight.get(fight.wcl_fight_id, [])
            if not fight_events:
                continue
            fight_start = fights_by_wcl_id[fight.wcl_fight_id]["startTime"]
            new_events = [
                {**e, "source_name": actor_name_by_id.get(e.get("sourceID"))}
                for e in _annotate_ability_names(
                    _relative_to_fight_start(fight_events, fight_start), ability_lookup
                )
            ]

            raw = await session.get(FightRawEvents, fight.raw_events.id)
            existing = [
                e
                for e in raw.boss_casts
                if e.get("ability_name") != VITRIOLIC_STASIS_NAME
            ]
            raw.boss_casts = existing + new_events
            raw.boss_cast_ability_names = distinct_ability_names(raw.boss_casts)
            updated += 1

        await session.commit()

    return updated


async def backfill() -> None:
    async with AsyncSessionLocal() as session:
        reports = list(
            await session.scalars(
                select(WarcraftLogsReport).where(WarcraftLogsReport.ignored.is_(False))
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
