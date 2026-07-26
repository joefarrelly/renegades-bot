#!/usr/bin/env python3
"""
One-off backfill of DroptimizerSim.hero_subtree_id onto sims ingested before that column
existed.

Usage (from inside the web container):
    python scripts/backfill_droptimizer_hero_subtree.py

hero_subtree_id can only be read from a report's own data.json (see
bot/raidbots_client.py:_active_hero_subtree_id), not derived from anything already stored on
DroptimizerSim, so this re-fetches each affected report by its already-stored report_id. Raidbots
only keeps reports for about 4 weeks -- rows whose report has since expired are skipped rather
than failing the whole run. Processed in batches of BATCH_SIZE, each batch committed in its own
session, matching the other backfill scripts in this repo. Safe to interrupt and re-run: only
rows still missing hero_subtree_id are re-queried each time.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402
from sqlalchemy import select  # noqa: E402

from bot.raidbots_client import (  # noqa: E402
    ReportNotFoundError,
    _active_hero_subtree_id,
    fetch_droptimizer_report,
)
from shared.database import AsyncSessionLocal  # noqa: E402
from shared.models import DroptimizerSim  # noqa: E402

BATCH_SIZE = 50


async def backfill() -> None:
    async with AsyncSessionLocal() as session:
        report_ids = list(
            await session.scalars(
                select(DroptimizerSim.report_id).where(
                    DroptimizerSim.hero_subtree_id.is_(None)
                )
            )
        )

    if not report_ids:
        print("No sims missing hero_subtree_id.", flush=True)
        return

    print(f"Backfilling hero_subtree_id for {len(report_ids)} sim(s)...", flush=True)
    updated = 0
    skipped = 0
    async with httpx.AsyncClient(timeout=30) as client:
        for batch_start in range(0, len(report_ids), BATCH_SIZE):
            batch = report_ids[batch_start : batch_start + BATCH_SIZE]
            async with AsyncSessionLocal() as session:
                for report_id in batch:
                    try:
                        data = await fetch_droptimizer_report(client, report_id)
                    except ReportNotFoundError:
                        print(f"  {report_id}: expired, skipping", flush=True)
                        skipped += 1
                        continue
                    except httpx.HTTPError as exc:
                        print(
                            f"  {report_id}: fetch failed ({exc}), skipping", flush=True
                        )
                        skipped += 1
                        continue

                    hero_subtree_id = _active_hero_subtree_id(
                        data["simbot"]["meta"]["rawFormData"]
                    )
                    if hero_subtree_id is None:
                        print(
                            f"  {report_id}: no hero subtree in report, skipping",
                            flush=True,
                        )
                        skipped += 1
                        continue

                    sim = await session.scalar(
                        select(DroptimizerSim).where(
                            DroptimizerSim.report_id == report_id
                        )
                    )
                    if sim is None:
                        continue
                    sim.hero_subtree_id = hero_subtree_id
                    updated += 1
                await session.commit()
            print(
                f"  [{min(batch_start + BATCH_SIZE, len(report_ids))}/{len(report_ids)}] "
                f"done so far: {updated} updated, {skipped} skipped",
                flush=True,
            )

    print(f"\nBackfill complete. {updated} updated, {skipped} skipped.", flush=True)


if __name__ == "__main__":
    asyncio.run(backfill())
