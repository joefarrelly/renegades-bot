#!/usr/bin/env python3
"""
One-off backfill of FightPositionCapture for the most recently ingested report.

Usage (from inside the bot container):
    python scripts/backfill_position_captures.py

Position captures now happen automatically at ingestion (see bot/cogs/logs.py), but pulls
ingested before that change have none. Scoped to just the latest report rather than the whole
history, to check real WCL point cost on a live batch before backfilling everything else.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402
from sqlalchemy import func, select  # noqa: E402
from sqlalchemy.orm import selectinload  # noqa: E402

from bot.wcl_client import fetch_rate_limit, get_token  # noqa: E402
from bot.wcl_positions import capture_position_window  # noqa: E402
from shared.database import AsyncSessionLocal  # noqa: E402
from shared.models import (  # noqa: E402
    Boss,
    BossPositionWindow,
    Fight,
    FightPositionCapture,
    WarcraftLogsReport,
)


async def backfill() -> None:
    token = await get_token()
    async with httpx.AsyncClient(timeout=60) as client:
        before = await fetch_rate_limit(client, token)
        print(
            f"Points before: {before['pointsSpentThisHour']:.2f} / {before['limitPerHour']}"
        )

        async with AsyncSessionLocal() as session:
            report = await session.scalar(
                select(WarcraftLogsReport)
                .where(WarcraftLogsReport.ignored.is_(False))
                .order_by(WarcraftLogsReport.start_time.desc())
            )
            if report is None:
                print("No ingested reports found.")
                return

            fights = list(
                await session.scalars(
                    select(Fight)
                    .where(Fight.report_id == report.id)
                    .options(selectinload(Fight.raw_events))
                    .order_by(Fight.pull_number)
                )
            )
            print(
                f"Report: {report.report_code} ({report.title}) -- {len(fights)} pull(s)"
            )

            boss_windows_cache: dict[str, list[BossPositionWindow]] = {}
            captured = 0
            skipped_existing = 0
            no_phase = 0

            for fight in fights:
                key = fight.boss_name.lower()
                if key not in boss_windows_cache:
                    boss = await session.scalar(
                        select(Boss)
                        .where(func.lower(Boss.name) == key)
                        .options(selectinload(Boss.position_windows))
                    )
                    boss_windows_cache[key] = boss.position_windows if boss else []
                windows = boss_windows_cache[key]

                for window in windows:
                    existing = await session.scalar(
                        select(FightPositionCapture).where(
                            FightPositionCapture.fight_id == fight.id,
                            FightPositionCapture.window_id == window.id,
                        )
                    )
                    if existing is not None:
                        skipped_existing += 1
                        continue

                    capture = await capture_position_window(
                        client,
                        token,
                        report.report_code,
                        fight.wcl_fight_id,
                        fight.id,
                        fight.raw_events.player_details,
                        window,
                    )
                    if capture is None:
                        no_phase += 1
                        print(
                            f"  pull {fight.pull_number} ({fight.boss_name}) / "
                            f"{window.label}: phase not reached, skipped"
                        )
                        continue

                    session.add(capture)
                    if window.bounding_box is None:
                        window.bounding_box = capture.bounding_box
                    await session.commit()
                    captured += 1
                    print(
                        f"  pull {fight.pull_number} ({fight.boss_name}) / "
                        f"{window.label}: captured ({len(capture.samples)} samples)"
                    )

        after = await fetch_rate_limit(client, token)
        print(
            f"\nPoints after: {after['pointsSpentThisHour']:.2f} / {after['limitPerHour']}"
        )
        print(
            f"Points spent this run: {after['pointsSpentThisHour'] - before['pointsSpentThisHour']:.2f}"
        )
        print(
            f"\nCaptured: {captured}, already existed: {skipped_existing}, "
            f"phase not reached: {no_phase}"
        )


if __name__ == "__main__":
    asyncio.run(backfill())
