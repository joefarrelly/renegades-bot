#!/usr/bin/env python3
"""
One-off backfill of the guild's recent Warcraft Logs history.

Usage (from inside the bot container):
    python scripts/backfill_wcl_reports.py

Only pulls reports from the last BACKFILL_WEEKS weeks — older reports get archived by WCL and
are only accessible via the subscriber /user API (a different OAuth flow), so a full-history
backfill isn't possible on the public client-credentials API anyway. Ingests any report not
already in the warcraftlogs_reports table via the same _ingest_report_data() the ongoing poller
uses, so anything the raid-window poller already picked up is skipped automatically.

Safe to re-run or interrupt (Ctrl+C) — already-ingested reports are always skipped, so it picks
up where it left off. Checks rateLimitData before each report and sleeps out the remainder of
the hour if the quota is nearly spent.
"""

import asyncio
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402
from sqlalchemy import select  # noqa: E402

from bot.cogs.logs import _ingest_report_data  # noqa: E402
from bot.config import settings  # noqa: E402
from bot.wcl_client import fetch_rate_limit, fetch_reports_page, get_token  # noqa: E402
from shared.database import AsyncSessionLocal  # noqa: E402
from shared.models import WarcraftLogsReport  # noqa: E402

BACKFILL_WEEKS = 4
RATE_LIMIT_SAFETY_MARGIN = (
    0.9  # pause once we've used this fraction of the hourly quota
)
TOKEN_REFRESH_INTERVAL_S = (
    50 * 60
)  # refresh well before a client-credentials token could expire


async def _collect_recent_report_codes(
    client: httpx.AsyncClient, token: str
) -> list[str]:
    since_ms = int(
        (datetime.now(tz=timezone.utc) - timedelta(weeks=BACKFILL_WEEKS)).timestamp()
        * 1000
    )
    codes: list[str] = []
    page = 1
    while True:
        result = await fetch_reports_page(
            client, token, settings.warcraftlogs_guild_id, since_ms, page=page
        )
        codes.extend(r["code"] for r in result["data"])
        print(
            f"  Listed page {page}: {len(result['data'])} reports (total so far: {len(codes)})"
        )
        if not result["has_more_pages"]:
            break
        page += 1
    return codes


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


async def backfill() -> None:
    token = await get_token()
    async with httpx.AsyncClient(timeout=60) as client:
        print(f"Listing reports from the last {BACKFILL_WEEKS} weeks...")
        codes = await _collect_recent_report_codes(client, token)
        print(f"Found {len(codes)} reports.\n")

        async with AsyncSessionLocal() as session:
            already_ingested = set(
                await session.scalars(select(WarcraftLogsReport.report_code))
            )
        to_ingest = [c for c in codes if c not in already_ingested]
        print(
            f"{len(already_ingested)} already ingested, {len(to_ingest)} to backfill.\n"
        )

        # Oldest first, so a partial/interrupted run still leaves a chronologically contiguous set.
        last_token_refresh = time.monotonic()
        for i, code in enumerate(reversed(to_ingest), start=1):
            if time.monotonic() - last_token_refresh > TOKEN_REFRESH_INTERVAL_S:
                token = await get_token()
                last_token_refresh = time.monotonic()
            await _wait_for_rate_limit(client, token)
            started = time.monotonic()
            await _ingest_report_data(client, token, code)
            print(
                f"  [{i}/{len(to_ingest)}] Ingested {code} ({time.monotonic() - started:.1f}s)"
            )

    print("\nBackfill complete.")


if __name__ == "__main__":
    asyncio.run(backfill())
