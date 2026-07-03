#!/usr/bin/env python3
"""
One-off backfill of FightRawEvents.damage_ability_names/debuff_ability_names for
already-ingested fights.

Usage (from inside the bot container):
    python scripts/backfill_damage_ability_names.py

Derived entirely from already-stored damage_taken/debuffs -- no WCL API calls, safe to run
anytime. See bot/wcl_analysis.py:distinct_ability_names for why these cached indexes exist.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402

from bot.wcl_analysis import distinct_ability_names  # noqa: E402
from shared.database import AsyncSessionLocal  # noqa: E402
from shared.models import FightRawEvents  # noqa: E402


async def backfill() -> None:
    async with AsyncSessionLocal() as session:
        rows = list(await session.scalars(select(FightRawEvents)))
        for row in rows:
            row.damage_ability_names = distinct_ability_names(row.damage_taken)
            row.debuff_ability_names = distinct_ability_names(row.debuffs)
        await session.commit()

    print(f"Backfilled {len(rows)} fight_raw_events row(s).")


if __name__ == "__main__":
    asyncio.run(backfill())
