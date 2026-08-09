#!/usr/bin/env python3
"""
Recompute Fight.analysis from stored FightRawEvents, with no Warcraft Logs API calls.

Usage (from inside the bot or web container):
    python scripts/reanalyze_fights.py
    python scripts/reanalyze_fights.py --current-season-only

Run this after changing analyze_fight() or anything it depends on (bot/wcl_analysis.py,
bot/tracked_abilities.py) to apply the new logic to already-ingested fights. Requires
FightRawEvents rows, which only exist for fights ingested after the raw-storage table was
added — older fights without raw_events are skipped and logged.

--current-season-only scopes the reanalyze to whichever season is currently live (see
reanalyze_all_fights's own docstring) instead of the whole ingested history — this is what the
setup web UI passes when adding/editing/deleting a TrackedAbility or RequiredBuffGroup triggers
this automatically. Omit the flag (the default here) for a full, whole-history pass, e.g. after
a real code change.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.wcl_reanalyze import reanalyze_all_fights  # noqa: E402


async def main(current_season_only: bool) -> None:
    updated, skipped = await reanalyze_all_fights(
        current_season_only=current_season_only
    )
    scope = "current season" if current_season_only else "all fights"
    print(
        f"Reanalyzed {updated} fights ({scope}), skipped {skipped} without raw_events.",
        flush=True,
    )


if __name__ == "__main__":
    asyncio.run(main("--current-season-only" in sys.argv[1:]))
