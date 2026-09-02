#!/usr/bin/env python3
"""
One-off recovery of a past week's Great Vault Mythic+ runs from raider.io.

Usage (from inside the bot container):
    python scripts/recover_mplus_vault_week.py            # the week that just ended
    python scripts/recover_mplus_vault_week.py 2026-08-26 # an explicit week_start (Wednesday)

Why this exists: bot/cogs/sync_vault.py used to *replace* WeeklyVault.mplus_runs on every sync
rather than accrue it. Blizzard only exposes the current M+ period, so a sync that ran after
Blizzard's period boundary but before that row stopped being `current_week_start()`'s row
overwrote a full week's `mplus_runs` with the (by then empty) source, permanently. sync_vault
now folds new runs into the stored row instead, but rows already flattened before that change
need their runs put back.

raider.io's `mythic_plus_previous_weekly_highest_level_runs` is the only remaining source for
last week's keystone runs (Blizzard has no past-period endpoint). It only covers the single most
recently finished week, so this has to run before the next weekly reset to be useful, and its
coverage is "wherever someone in the group ran the raider.io addon" -- good for most guild
raiders, not guaranteed complete. Runs are unioned into whatever is already on the row
(deduped by dungeon+timestamp), so re-running is safe and never removes anything.
"""

import asyncio
import datetime
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402
from sqlalchemy import select  # noqa: E402

from bot.cogs.sync_vault import _merge_mplus_runs, _mplus_runs_this_week  # noqa: E402
from bot.raiderio_client import (  # noqa: E402
    fetch_character_mplus_previous_weekly_runs,
)
from shared.database import AsyncSessionLocal  # noqa: E402
from shared.models import Raider, WeeklyVault  # noqa: E402
from shared.vault import current_week_start  # noqa: E402


def _target_week() -> datetime.date:
    if len(sys.argv) > 1:
        week = datetime.date.fromisoformat(sys.argv[1])
        if week.weekday() != 2:  # Wednesday, the reset boundary
            sys.exit(f"{week} is not a Wednesday; week_start must be a reset boundary.")
        return week
    return current_week_start() - datetime.timedelta(days=7)


async def recover() -> None:
    week_start = _target_week()
    if week_start < current_week_start() - datetime.timedelta(days=7):
        print(
            f"Warning: {week_start} is older than the week raider.io still exposes as "
            "'previous'. Expect empty results unless the data was already partially there."
        )

    async with AsyncSessionLocal() as session:
        raiders = list(
            await session.scalars(
                select(Raider).where(
                    Raider.is_active == True,  # noqa: E712
                    Raider.discord_id.is_not(None),
                )
            )
        )
        print(
            f"Recovering M+ vault runs for week {week_start} ({len(raiders)} raiders)\n"
        )

        rows_changed = 0
        runs_added = 0
        async with httpx.AsyncClient(timeout=15) as client:
            for raider in raiders:
                previous_runs = await fetch_character_mplus_previous_weekly_runs(
                    client, raider.realm_slug, raider.character_name
                )
                in_window = _mplus_runs_this_week(previous_runs, week_start)
                if not in_window:
                    continue

                row = await session.scalar(
                    select(WeeklyVault).where(
                        WeeklyVault.raider_id == raider.id,
                        WeeklyVault.week_start == week_start,
                    )
                )
                if row is None:
                    print(
                        f"  {raider.character_name}: raider.io has "
                        f"{len(in_window)} run(s) but no WeeklyVault row for this week, skipping"
                    )
                    continue

                before = row.mplus_runs or []
                merged = _merge_mplus_runs(before, in_window)
                if len(merged) == len(before):
                    continue

                row.mplus_runs = merged
                rows_changed += 1
                runs_added += len(merged) - len(before)
                print(
                    f"  {raider.character_name}: {len(before)} -> {len(merged)} run(s)"
                )

        await session.commit()

    print(
        f"\nRecovery complete. {rows_changed} row(s) updated, {runs_added} run(s) restored."
    )


if __name__ == "__main__":
    asyncio.run(recover())
