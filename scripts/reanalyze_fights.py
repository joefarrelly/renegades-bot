#!/usr/bin/env python3
"""
Recompute Fight.analysis from stored FightRawEvents, with no Warcraft Logs API calls.

Usage (from inside the bot or web container):
    python scripts/reanalyze_fights.py

Run this after changing analyze_fight() or anything it depends on (bot/wcl_analysis.py,
bot/tracked_abilities.py) to apply the new logic to already-ingested fights. Requires
FightRawEvents rows, which only exist for fights ingested after the raw-storage table was
added — older fights without raw_events are skipped and logged.

Note: adding/editing/deleting a TrackedAbility via the setup web UI already triggers this
automatically, so a manual run is only needed after a code change.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.wcl_reanalyze import reanalyze_all_fights  # noqa: E402


async def main() -> None:
    updated, skipped = await reanalyze_all_fights()
    print(
        f"Reanalyzed {updated} fights, skipped {skipped} without raw_events.",
        flush=True,
    )


if __name__ == "__main__":
    asyncio.run(main())
