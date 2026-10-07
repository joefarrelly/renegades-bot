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
import logging
from typing import NamedTuple

import httpx

from bot.config import settings

log = logging.getLogger(__name__)

BASE_URL = "https://raider.io/api/v1"

_THIS_WEEK_FIELD = "mythic_plus_weekly_highest_level_runs"
_PREVIOUS_WEEK_FIELD = "mythic_plus_previous_weekly_highest_level_runs"


class WeeklyMplusRuns(NamedTuple):
    """One character's keystone runs for this week and the week that just ended, each as
    {"dungeon_name", "keystone_level", "completed_timestamp"} (ms epoch, matching the shape
    bot/blizzard.py:fetch_character_mplus_current_period returns so they merge directly).
    """

    this_week: list[dict]
    previous_week: list[dict]


def _parse_runs(runs: list[dict]) -> list[dict]:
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


async def fetch_character_mplus_weekly_runs(
    client: httpx.AsyncClient, realm: str, name: str
) -> WeeklyMplusRuns:
    """Returns this character's Mythic+ runs for this week and for the week that just ended, in
    one request. Both lists are empty if the character isn't found.

    Uses the `..._weekly_highest_level_runs` fields, not `mythic_plus_recent_runs`: the latter
    is capped to a fixed recent-N count regardless of week boundary (confirmed live 2026-08-21
    that a busy character's 10 most recent runs didn't even cover the whole current week). The
    weekly fields are capped too (confirmed live 2026-10-07: at most 10 runs, highest level
    first), which never matters for the Great Vault, since only the 1st/4th/8th-highest run fills
    a slot (shared/vault.py:MPLUS_SLOT_THRESHOLDS).

    The previous-week list is the only source for last week's runs once reset has passed
    (Blizzard only exposes the current period), and stays available until the next reset. That
    lets bot/cogs/sync_vault.py fold in runs raider.io only learned about after the week ended,
    confirmed real 2026-10-07: a pug run absent from every sync before reset showed up on
    raider.io later.

    This is a supplementary source, not a required one (Blizzard's own data is the baseline): any
    request failure (raider.io down, rate limited, unexpected response shape) is logged and
    returns empty lists rather than raising, so an outage degrades to Blizzard-only instead of
    breaking the whole vault sync for every raider.
    """
    try:
        resp = await client.get(
            f"{BASE_URL}/characters/profile",
            params={
                "region": settings.bnet_region,
                "realm": realm,
                "name": name,
                "fields": f"{_THIS_WEEK_FIELD},{_PREVIOUS_WEEK_FIELD}",
            },
        )
        if resp.status_code == 404:
            return WeeklyMplusRuns([], [])
        resp.raise_for_status()
        body = resp.json()
        return WeeklyMplusRuns(
            this_week=_parse_runs(body.get(_THIS_WEEK_FIELD, [])),
            previous_week=_parse_runs(body.get(_PREVIOUS_WEEK_FIELD, [])),
        )
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        log.warning(
            "raider.io M+ fetch failed for %s-%s, using Blizzard data only: %r",
            name,
            realm,
            exc,
        )
        return WeeklyMplusRuns([], [])
