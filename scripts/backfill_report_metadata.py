#!/usr/bin/env python3
"""
One-off refresh of title/zone_name/owner_name for already-ingested Warcraft Logs reports.

Usage (from inside the bot container):
    python scripts/backfill_report_metadata.py

Older ingests captured these fields only once, at first sight of a report — but a report that
was still live when first polled has no zone yet, so it got permanently stuck with a null
zone_name (and an owner_name never captured at all, since that field didn't exist yet). This
re-runs _ingest_report_data() for every report already in the table: since all its fights are
already stored, it takes the "no new fights" early-return path and never touches the
archived-prone event queries, just refreshing title/zone_name/owner_name from the current WCL
metadata.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402
from sqlalchemy import select  # noqa: E402

from bot.cogs.logs import _ingest_report_data  # noqa: E402
from bot.wcl_client import get_token  # noqa: E402
from shared.database import AsyncSessionLocal  # noqa: E402
from shared.models import WarcraftLogsReport  # noqa: E402


async def backfill() -> None:
    async with AsyncSessionLocal() as session:
        codes = list(await session.scalars(select(WarcraftLogsReport.report_code)))

    if not codes:
        print("No ingested reports found.", flush=True)
        return

    print(f"Refreshing metadata for {len(codes)} report(s)...", flush=True)
    token = await get_token()
    async with httpx.AsyncClient(timeout=60) as client:
        for i, code in enumerate(codes, start=1):
            await _ingest_report_data(client, token, code)
            print(f"  [{i}/{len(codes)}] Refreshed {code}", flush=True)

    print(
        f"\nMetadata backfill complete. {len(codes)} report(s) refreshed.", flush=True
    )


if __name__ == "__main__":
    asyncio.run(backfill())
