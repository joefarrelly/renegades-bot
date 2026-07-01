#!/usr/bin/env python3
"""
Recompute Fight.analysis from stored FightRawEvents, with no Warcraft Logs API calls.

Usage (from inside the bot or web container):
    python scripts/reanalyze_fights.py

Run this after changing analyze_fight() or anything it depends on (bot/wcl_analysis.py,
bot/wcl_cooldowns.py) to apply the new logic to already-ingested fights. Requires
FightRawEvents rows, which only exist for fights ingested after the raw-storage table was
added — older fights without raw_events are skipped and logged.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.orm import selectinload  # noqa: E402

from bot.wcl_analysis import analyze_fight  # noqa: E402
from shared.database import AsyncSessionLocal  # noqa: E402
from shared.models import Fight  # noqa: E402


def _actors_from_player_details(player_details: dict | list) -> list[dict]:
    """analyze_fight expects masterData.actors shape ({id, name, subType}); derive it from
    the per-fight roster already embedded in stored player_details.

    WCL returns an empty list (not the usual {tanks, healers, dps} dict) for zero-duration
    filler fights with no roster — treat that as an empty actor list.
    """
    if isinstance(player_details, list):
        return []
    return [
        {"id": player["id"], "name": player["name"], "subType": player["type"]}
        for role_players in player_details.values()
        for player in role_players
    ]


async def reanalyze() -> None:
    async with AsyncSessionLocal() as session:
        fights = list(
            await session.scalars(select(Fight).options(selectinload(Fight.raw_events)))
        )

        skipped = 0
        updated = 0
        for fight in fights:
            if fight.raw_events is None:
                skipped += 1
                continue

            fight.analysis = analyze_fight(
                actors=_actors_from_player_details(fight.raw_events.player_details),
                deaths=fight.raw_events.deaths,
                damage_taken=fight.raw_events.damage_taken,
                casts=fight.raw_events.casts,
                buffs=fight.raw_events.buffs,
            )
            updated += 1

        await session.commit()

    print(f"Reanalyzed {updated} fights, skipped {skipped} without raw_events.")


if __name__ == "__main__":
    asyncio.run(reanalyze())
