#!/usr/bin/env python3
"""
One-off backfill of FightRawEvents.damage_ability_names/debuff_ability_names/
death_only_ability_names for already-ingested fights.

Usage (from inside the bot container):
    python scripts/backfill_damage_ability_names.py

Derived entirely from already-stored damage_taken/debuffs/deaths: no WCL API calls, safe to run
anytime. See bot/wcl_analysis.py:distinct_ability_names/distinct_death_only_ability_names for
why these cached indexes exist.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402

from bot.wcl_analysis import (  # noqa: E402
    distinct_ability_names,
    distinct_death_only_ability_names,
    player_actor_ids,
)
from shared.database import AsyncSessionLocal  # noqa: E402
from shared.models import FightRawEvents  # noqa: E402

BATCH_SIZE = 10


async def backfill() -> None:
    async with AsyncSessionLocal() as session:
        ids = list(await session.scalars(select(FightRawEvents.id)))

    if not ids:
        print("No fight_raw_events rows found.", flush=True)
        return

    print(f"Backfilling {len(ids)} fight_raw_events row(s)...", flush=True)
    # One batch per session/commit rather than loading every row's full JSON blobs (casts,
    # damage_taken, buffs, ...) into a single session at once: committing and closing the
    # session after each batch lets its memory be reclaimed before the next batch is fetched.
    for start in range(0, len(ids), BATCH_SIZE):
        batch_ids = ids[start : start + BATCH_SIZE]
        async with AsyncSessionLocal() as session:
            rows = list(
                await session.scalars(
                    select(FightRawEvents).where(FightRawEvents.id.in_(batch_ids))
                )
            )
            for row in rows:
                row.damage_ability_names = distinct_ability_names(
                    row.damage_taken,
                    exclude_self_sourced=True,
                    exclude_source_ids=player_actor_ids(row.player_details),
                )
                row.debuff_ability_names = distinct_ability_names(row.debuffs)
                row.death_only_ability_names = distinct_death_only_ability_names(
                    row.deaths, row.damage_taken
                )
            await session.commit()
        print(f"  [{min(start + BATCH_SIZE, len(ids))}/{len(ids)}]", flush=True)

    print(f"Backfilled {len(ids)} fight_raw_events row(s).", flush=True)


if __name__ == "__main__":
    asyncio.run(backfill())
