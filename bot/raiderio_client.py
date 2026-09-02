"""raider.io public API client: https://raider.io/api

No auth required. Used as a second source for a character's weekly Mythic+ runs, alongside
Blizzard's own (bot/blizzard.py:fetch_character_mplus_current_period) -- see
bot/cogs/sync_vault.py:_merge_mplus_runs for why one source alone isn't reliable. raider.io's own
data is itself not guaranteed complete either (it depends on someone in the group having their
addon installed, confirmed live 2026-08-21 by cross-referencing Blizzard's own current-period
endpoint, which occasionally has a run raider.io's list doesn't), so this is deliberately unioned
with Blizzard's data downstream rather than replacing it.
"""

import datetime

import httpx

from bot.config import settings

BASE_URL = "https://raider.io/api/v1"


async def fetch_character_mplus_weekly_runs(
    client: httpx.AsyncClient, realm: str, name: str
) -> list[dict]:
    """Returns this character's highest-level Mythic+ run per completion this week, as
    {"dungeon_name", "keystone_level", "completed_timestamp"} (ms epoch, matching the shape
    bot/blizzard.py:fetch_character_mplus_current_period returns so the two can be merged
    directly). `[]` if the character isn't found or has no runs this week. Uses
    `mythic_plus_weekly_highest_level_runs`, not `mythic_plus_recent_runs`: the latter is capped
    to a fixed recent-N count regardless of week boundary (confirmed live 2026-08-21 that a
    busy character's 10 most recent runs didn't even cover the whole current week), while the
    weekly field is the actual per-week run list this needs.

    This is a supplementary source, not a required one (Blizzard's own data is the baseline --
    see bot/cogs/sync_vault.py:_merge_mplus_runs): any request failure (raider.io down, rate
    limited, unexpected response shape) returns `[]` rather than raising, so an outage here
    degrades to Blizzard-only instead of breaking the whole vault sync for every raider.
    """
    try:
        resp = await client.get(
            f"{BASE_URL}/characters/profile",
            params={
                "region": settings.bnet_region,
                "realm": realm,
                "name": name,
                "fields": "mythic_plus_weekly_highest_level_runs",
            },
        )
        if resp.status_code == 404:
            return []
        resp.raise_for_status()
        runs = resp.json().get("mythic_plus_weekly_highest_level_runs", [])
        return [
            {
                "dungeon_name": run["dungeon"],
                "keystone_level": run["mythic_level"],
                "completed_timestamp": int(
                    datetime.datetime.fromisoformat(
                        run["completed_at"].replace("Z", "+00:00")
                    ).timestamp()
                    * 1000
                ),
            }
            for run in runs
        ]
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return []


async def fetch_character_mplus_previous_weekly_runs(
    client: httpx.AsyncClient, realm: str, name: str
) -> list[dict]:
    """The same shape as fetch_character_mplus_weekly_runs, but for the week that just ended
    (`mythic_plus_previous_weekly_highest_level_runs`). Blizzard's own API only ever exposes the
    *current* M+ period, so this is the only way to recover a character's completed keystone runs
    for last week once reset has passed: available for the previous week only, and gone once the
    week after that begins. Same failure-tolerance contract as the sibling function: any error
    returns `[]`.
    """
    try:
        resp = await client.get(
            f"{BASE_URL}/characters/profile",
            params={
                "region": settings.bnet_region,
                "realm": realm,
                "name": name,
                "fields": "mythic_plus_previous_weekly_highest_level_runs",
            },
        )
        if resp.status_code == 404:
            return []
        resp.raise_for_status()
        runs = resp.json().get("mythic_plus_previous_weekly_highest_level_runs", [])
        return [
            {
                "dungeon_name": run["dungeon"],
                "keystone_level": run["mythic_level"],
                "completed_timestamp": int(
                    datetime.datetime.fromisoformat(
                        run["completed_at"].replace("Z", "+00:00")
                    ).timestamp()
                    * 1000
                ),
            }
            for run in runs
        ]
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return []
