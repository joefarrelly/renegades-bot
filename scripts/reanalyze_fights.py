#!/usr/bin/env python3
"""
Recompute Fight.analysis from stored FightRawEvents, with no Warcraft Logs API calls.

Usage (from inside the bot or web container):
    python scripts/reanalyze_fights.py
    python scripts/reanalyze_fights.py --current-season-only
    python scripts/reanalyze_fights.py --report-id 42

Run this after changing analyze_fight() or anything it depends on (bot/wcl_analysis.py,
bot/tracked_abilities.py) to apply the new logic to already-ingested fights. Requires
FightRawEvents rows, which only exist for fights ingested after the raw-storage table was
added: older fights without raw_events are skipped and counted.

--current-season-only and --report-id scope the pass (see bot/wcl_reanalyze.py:reanalyze_fights
for what each means). The setup web UI passes --current-season-only when a TrackedAbility or
RequiredBuffGroup edit triggers this; /admin/'s Reanalyze button passes --report-id when one is
picked. With neither, a full whole-history pass, e.g. after a real code change.
"""

import argparse
import asyncio
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.wcl_reanalyze import reanalyze_fights  # noqa: E402


async def main(current_season_only: bool, report_id: int | None) -> None:
    updated, skipped = await reanalyze_fights(
        current_season_only=current_season_only, report_id=report_id
    )
    if report_id is not None:
        scope = f"report {report_id}"
    elif current_season_only:
        scope = "current season"
    else:
        scope = "all fights"
    print(
        f"Reanalyzed {updated} fights ({scope}), skipped {skipped} without raw_events.",
        flush=True,
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    parser = argparse.ArgumentParser(
        description="Recompute fight analysis from stored events."
    )
    parser.add_argument("--current-season-only", action="store_true")
    parser.add_argument("--report-id", type=int)
    args = parser.parse_args()
    asyncio.run(main(args.current_season_only, args.report_id))
