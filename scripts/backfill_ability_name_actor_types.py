#!/usr/bin/env python3
"""
One-off recompute of FightRawEvents.damage_ability_names using live actor types, for
already-ingested fights.

Usage (from inside the bot container):
    python scripts/backfill_ability_name_actor_types.py

scripts/backfill_damage_ability_names.py's exclude_source_ids (built from stored
player_details, no WCL calls) only catches events sourced by an actual roster player. Some
mechanics -- e.g. The Coiled Altar's Mind Control -- instead spawn a boss-owned Pet-typed actor
(confirmed live: "Lord of the Dead", WCL type "Pet") that casts the possessed player's own spec
abilities, which is neither a roster player nor a real NPC/add. Only WCL's live masterData.actors
`type` field can tell that apart from a real boss mechanic (see bot/wcl_client.py's module
docstring on Player/NPC/Pet), so this re-fetches just each report's actor list (cheap, flat-cost
metadata -- no event data) and recomputes damage_ability_names from the already-stored
damage_taken with bot/wcl_analysis.py:distinct_ability_names' allowed_source_ids=npc_source_ids,
the same NPC-only allow-list live ingestion (bot/cogs/logs.py) already uses.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402
from sqlalchemy import select  # noqa: E402

from bot.wcl_analysis import distinct_ability_names  # noqa: E402
from bot.wcl_client import fetch_report_fights, get_token  # noqa: E402
from shared.database import AsyncSessionLocal  # noqa: E402
from shared.models import Fight, FightRawEvents, WarcraftLogsReport  # noqa: E402


async def backfill() -> None:
    async with AsyncSessionLocal() as session:
        reports = list(
            await session.scalars(
                select(WarcraftLogsReport).where(WarcraftLogsReport.ignored.is_(False))
            )
        )

    if not reports:
        print("No ingested reports found.", flush=True)
        return

    print(
        f"Recomputing damage_ability_names for {len(reports)} report(s)...", flush=True
    )
    token = await get_token()
    total_updated = 0
    async with httpx.AsyncClient(timeout=60) as client:
        for i, report in enumerate(reports, start=1):
            wcl_report = await fetch_report_fights(client, token, report.report_code)
            if wcl_report is None:
                print(f"  [{i}/{len(reports)}] Skipping archived {report.report_code}")
                continue
            npc_source_ids = {
                a["id"]
                for a in wcl_report["masterData"]["actors"]
                if a.get("type") == "NPC"
            }
            async with AsyncSessionLocal() as session:
                rows = list(
                    await session.scalars(
                        select(FightRawEvents)
                        .join(Fight, Fight.id == FightRawEvents.fight_id)
                        .where(Fight.report_id == report.id)
                    )
                )
                for row in rows:
                    row.damage_ability_names = distinct_ability_names(
                        row.damage_taken,
                        exclude_self_sourced=True,
                        allowed_source_ids=npc_source_ids,
                    )
                    total_updated += 1
                await session.commit()
            print(f"  [{i}/{len(reports)}] {report.report_code}: {len(rows)} fight(s)")

    print(f"\nRecompute complete. {total_updated} fight(s) updated.", flush=True)


if __name__ == "__main__":
    asyncio.run(backfill())
