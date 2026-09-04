#!/usr/bin/env python3
"""
One-off repair of WeeklyVault.mplus_runs rows already corrupted by the cross-source duplicate
bug fixed in bot/cogs/sync_vault.py:_merge_mplus_runs (see that function's docstring): Blizzard's
and raider.io's completed_timestamp for the exact same real run can differ by up to 1s, and the
old exact-timestamp dedup key let both through as if they were two separate runs. Once
accretive (f41699d, "Accrue Great Vault M+ runs instead of overwriting each sync") that
duplicate then never self-corrected on a later sync.

Usage (from inside the bot container):
    python scripts/dedupe_mplus_vault_runs.py

Runs entirely against already-stored data -- no WCL/Blizzard/raider.io calls. Re-applies the
now-windowed _merge_mplus_runs to each row's own mplus_runs (self-merge, first-occurrence wins)
and writes back only the rows that actually shrink. Safe to interrupt and re-run: idempotent,
since a row already deduped has nothing left to collapse.

A handful of pre-completed_timestamp rows (week_start 2026-08-05, before that field existed) are
left untouched -- there's nothing to dedupe by, and they're several weeks old regardless.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402

from bot.cogs.sync_vault import _merge_mplus_runs  # noqa: E402
from shared.database import AsyncSessionLocal  # noqa: E402
from shared.models import WeeklyVault  # noqa: E402


async def dedupe() -> None:
    async with AsyncSessionLocal() as session:
        rows = list(await session.scalars(select(WeeklyVault)))
        updated = 0
        runs_removed = 0
        for row in rows:
            runs = row.mplus_runs or []
            if not runs or not all("completed_timestamp" in r for r in runs):
                continue
            deduped = _merge_mplus_runs(runs)
            if len(deduped) == len(runs):
                continue
            print(
                f"  raider {row.raider_id}, week {row.week_start}: "
                f"{len(runs)} -> {len(deduped)} run(s)"
            )
            row.mplus_runs = deduped
            updated += 1
            runs_removed += len(runs) - len(deduped)

        await session.commit()

    print(
        f"\nDedupe complete. {updated} row(s) updated, {runs_removed} duplicate(s) removed."
    )


if __name__ == "__main__":
    asyncio.run(dedupe())
