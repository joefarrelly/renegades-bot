#!/usr/bin/env python3
"""
One-off backfill of Fight.fight_percentage for already-ingested fights.

Usage (from inside the bot container):
    python scripts/backfill_fight_percentage.py

fightPercentage was added to the fetch_report_fights query in bot/wcl_client.py after these
fights were ingested. Unlike scripts/backfill_fight_events.py, this only calls
fetch_report_fights (one cheap query per report, no event data), so it's much lighter than a
full raw-events backfill when all that's missing is this one field.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402
from sqlalchemy import select  # noqa: E402

from bot.wcl_client import fetch_report_fights, get_token  # noqa: E402
from shared.database import AsyncSessionLocal  # noqa: E402
from shared.models import Fight, WarcraftLogsReport  # noqa: E402


async def backfill() -> None:
    async with AsyncSessionLocal() as session:
        reports = list(
            await session.scalars(
                select(WarcraftLogsReport).where(WarcraftLogsReport.ignored.is_(False))
            )
        )

    token = await get_token()
    total_updated = 0
    async with httpx.AsyncClient(timeout=60) as client:
        for i, db_report in enumerate(reports, start=1):
            report = await fetch_report_fights(client, token, db_report.report_code)
            if report is None:
                print(
                    f"  [{i}/{len(reports)}] {db_report.report_code}: not found, skipped"
                )
                continue

            fight_percentage_by_wcl_id = {
                f["id"]: f.get("fightPercentage") for f in report["fights"]
            }
            async with AsyncSessionLocal() as session:
                fights = list(
                    await session.scalars(
                        select(Fight).where(Fight.report_id == db_report.id)
                    )
                )
                updated = 0
                for fight in fights:
                    if fight.wcl_fight_id in fight_percentage_by_wcl_id:
                        fight.fight_percentage = fight_percentage_by_wcl_id[
                            fight.wcl_fight_id
                        ]
                        updated += 1
                await session.commit()

            total_updated += updated
            print(
                f"  [{i}/{len(reports)}] {db_report.report_code}: {updated} fight(s) updated"
            )

    print(f"\nBackfill complete. {total_updated} fight(s) updated.")


if __name__ == "__main__":
    asyncio.run(backfill())
