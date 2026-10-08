"""Warcraft Logs v2 API client (OAuth client-credentials + GraphQL).

The only place in the codebase that talks to the WCL v2 API. Key constraints learned from the
live API, not obvious from the docs:

- Events must be fetched once per report per dataType (not per fight) and grouped locally by the
  `fight` field each event carries: per-fight queries multiply overhead for no benefit.
- The `Buffs` dataType is enormous unfiltered (1M+ events/report): always pass `filterExpression`
  (WCL query-string syntax) to scope it. `Healing` has the same problem but no small fixed
  ability-name vocabulary to filter by, so bot/cogs/logs.py fetches it per-fight instead, scoped
  to just that fight's dying players and their death windows.
- `Healing` conflates real heals (`type: "heal"`) with damage shields being consumed
  (`type: "absorbed"`, e.g. Will of the Necropolis). Both are tracked separately downstream, since
  an absorb consumption isn't "healed up" and carries no HP snapshot.
- WCL archives reports after some retention window; archived reports are only accessible via the
  subscriber `/user` API (a different OAuth flow), which we don't have. `ReportArchivedError`
  below is what callers catch to skip them.
- `hostilityType` (`Friendlies` | `Enemies`) scopes an `events()` query by which side the *target*
  is on. `Debuffs` + `hostilityType: Friendlies` returns boss-applied debuffs on players (~1-10k
  events/report, confirmed live), cheap enough to fetch unfiltered by ability name unlike `Buffs`.
- `masterData.actors` must request the `type` field (not just `subType`) to tell real bosses/adds
  (`type: "NPC"`) apart from player-owned pets/totems/summons (`type: "Pet"`): a naive
  `!= "Player"` filter lets pet-attributed self-debuffs through as if they were boss mechanics.
- A fight's actual boss unit(s) come from `enemyNPCs` filtered to `subType == "Boss"`
  (fetch_fight_boss_actors), not from matching `Fight.boss_name` against a unit's name: confirmed
  on a live report that the encounter/boss-slot name and the in-combat unit name don't always
  match, and some encounters have multiple boss-tagged units.
- `includeResources: true` makes WCL periodically (roughly once/sec/actor) attach
  `x`/`y`/`hitPoints`/`facing` to an event's *target*, not its source. This is the only source of
  position data; see bot/wcl_positions.py.
- WCL exposes no map/floorplan imagery via the API at all (`ReportMap`/`GameMap` are just
  `{id, name}`), and world markers (`WORLD_MARKER_PLACED` in the raw combat log) aren't
  retrievable at all: they carry no source/target actor or ability id, so they don't fit anywhere
  in WCL's actor/ability-centric event model. Target markers (assigned to a unit via
  `SET_RAID_TARGET`) are a different thing and *are* retrievable, not as a dedicated dataType but
  as optional `sourceMarker`/`targetMarker` fields WCL attaches to any regular event whenever the
  actor happens to be marked at that moment.
- A `table` aura query's `bands` reflect real uptime within the queried window even if the buff was
  applied before it, unlike `events`, which only returns an `applybuff` if one fired inside that
  exact window. See fetch_report_table for why it can't be combined with `filterExpression`.
"""

from base64 import b64encode
from time import monotonic
from typing import Any

import httpx

from bot.config import settings

TOKEN_URL = "https://www.warcraftlogs.com/oauth/token"
GRAPHQL_URL = "https://www.warcraftlogs.com/api/v2/client"


class ReportArchivedError(RuntimeError):
    """Report content is archived and only accessible via the subscriber /user API."""


# Refetch this long before WCL's stated expiry, so a token never lapses mid-poll.
_TOKEN_EXPIRY_MARGIN_S = 300

_cached_token: str | None = None
_cached_token_expires_at = 0.0
# The token WCL most recently rejected (see graphql). A caller fetches a token once per poll
# tick/request and threads it through dozens of calls, so any later call still holding it is
# swapped for the replacement up front instead of paying a guaranteed 401 each time.
_rejected_token: str | None = None


async def get_token() -> str:
    """Returns a cached client-credentials token, fetching a new one only once it nears expiry.

    The raid-night poller calls this every tick (as often as every 10s while a report is live),
    and fetching a fresh token each time got WCL's token endpoint to 429 the poller mid-raid.
    The cache is per process, so the bot and web containers each hold their own.
    """
    global _cached_token, _cached_token_expires_at
    if _cached_token is not None and monotonic() < _cached_token_expires_at:
        return _cached_token
    credentials = b64encode(
        f"{settings.warcraftlogs_client_id}:{settings.warcraftlogs_client_secret}".encode()
    ).decode()
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            TOKEN_URL,
            headers={"Authorization": f"Basic {credentials}"},
            data={"grant_type": "client_credentials"},
        )
        resp.raise_for_status()
    body = resp.json()
    _cached_token = body["access_token"]
    _cached_token_expires_at = monotonic() + body["expires_in"] - _TOKEN_EXPIRY_MARGIN_S
    return _cached_token


def _forget_token(token: str) -> None:
    """Marks token as rejected and drops it from the cache, so get_token fetches a new one."""
    global _cached_token, _cached_token_expires_at, _rejected_token
    _rejected_token = token
    if _cached_token == token:
        _cached_token = None
        _cached_token_expires_at = 0.0


async def _post_graphql(
    client: httpx.AsyncClient, token: str, query: str, variables: dict[str, Any]
) -> httpx.Response:
    return await client.post(
        GRAPHQL_URL,
        headers={"Authorization": f"Bearer {token}"},
        json={"query": query, "variables": variables},
    )


async def graphql(
    client: httpx.AsyncClient, token: str, query: str, variables: dict[str, Any]
) -> dict[str, Any]:
    """POSTs one GraphQL query and returns its `data`.

    A 401 means WCL stopped accepting the token before get_token's cached expiry: confirmed in
    prod, where a token fetched at bot startup (2026-09-30) started getting 401s on 2026-10-07
    and, with nothing ever discarding it, every poll for that whole raid night reused it and
    failed. So a 401 drops the token and retries once with a fresh one; a second 401 means the
    credentials themselves are bad and is raised.
    """
    if token == _rejected_token and _cached_token is not None:
        token = _cached_token
    resp = await _post_graphql(client, token, query, variables)
    if resp.status_code == httpx.codes.UNAUTHORIZED:
        _forget_token(token)
        resp = await _post_graphql(client, await get_token(), query, variables)
    resp.raise_for_status()
    body = resp.json()
    if "errors" in body:
        message = str(body["errors"])
        if "archived" in message.lower():
            raise ReportArchivedError(message)
        raise RuntimeError(f"Warcraft Logs GraphQL error: {body['errors']}")
    return body["data"]


async def fetch_rate_limit(client: httpx.AsyncClient, token: str) -> dict[str, Any]:
    query = """
    query {
      rateLimitData {
        limitPerHour
        pointsSpentThisHour
        pointsResetIn
      }
    }
    """
    data = await graphql(client, token, query, {})
    return data["rateLimitData"]


async def fetch_recent_reports(
    client: httpx.AsyncClient, token: str, guild_id: int, since_ms: int
) -> list[dict[str, Any]]:
    """Return the newest page of reports for the guild starting after since_ms.

    Only used by the ongoing raid-window poller, which never expects more than a page's worth
    of new reports; use fetch_reports_page directly if you need to paginate (e.g. backfilling).
    """
    page = await fetch_reports_page(client, token, guild_id, since_ms, page=1)
    return page["data"]


async def fetch_reports_page(
    client: httpx.AsyncClient, token: str, guild_id: int, since_ms: int, page: int
) -> dict[str, Any]:
    """Return one page of reports for the guild starting after since_ms (epoch milliseconds)."""
    query = """
    query ($guildID: Int!, $startTime: Float!, $page: Int!) {
      reportData {
        reports(guildID: $guildID, startTime: $startTime, page: $page, limit: 25) {
          data {
            code
            title
            startTime
            endTime
            zone {
              name
            }
          }
          has_more_pages
        }
      }
    }
    """
    data = await graphql(
        client,
        token,
        query,
        {"guildID": guild_id, "startTime": since_ms, "page": page},
    )
    return data["reportData"]["reports"]


async def fetch_report_fights(
    client: httpx.AsyncClient, token: str, code: str
) -> dict[str, Any] | None:
    """Return the report's metadata, fights, and actors (all types: Player/NPC/Pet: since
    callers need NPC actor ids to distinguish boss-sourced Debuffs from player pet/totem ones,
    not just the player roster).

    Each fight carries its own phaseTransitions here so ingestion (bot/cogs/logs.py) can feed
    them straight into capture_position_window without a separate fetch_fight_phase_data call
    per fight: fetch_fight_phase_data remains for callers (the /logs/ on-demand fallback,
    bot/wcl_phases.py's nightly example-phases sync) that don't already have this bulk fetch
    in hand.
    """
    query = """
    query ($code: String!) {
      reportData {
        report(code: $code) {
          title
          startTime
          endTime
          zone {
            name
          }
          owner {
            name
          }
          fights {
            id
            name
            encounterID
            difficulty
            kill
            startTime
            endTime
            fightPercentage
            phaseTransitions {
              id
              startTime
            }
          }
          masterData {
            actors {
              id
              name
              type
              subType
            }
            abilities {
              gameID
              name
              icon
            }
          }
        }
      }
    }
    """
    data = await graphql(client, token, query, {"code": code})
    return data["reportData"]["report"]


async def fetch_fight_phase_data(
    client: httpx.AsyncClient, token: str, code: str, wcl_fight_id: int
) -> dict[str, Any] | None:
    """Return one fight's phase-transition timestamps, for resolving a BossPositionWindow's
    configured phase indices into actual timestamps.

    A single-fight, single-purpose query (not part of fetch_report_fights' bulk fetch) since it's
    only called on-demand when an officer opens a pull's position-playback view, not at ingest.
    """
    query = """
    query ($code: String!, $fightIDs: [Int]!) {
      reportData {
        report(code: $code) {
          fights(fightIDs: $fightIDs) {
            phaseTransitions {
              id
              startTime
            }
          }
        }
      }
    }
    """
    data = await graphql(
        client, token, query, {"code": code, "fightIDs": [wcl_fight_id]}
    )
    fights = data["reportData"]["report"]["fights"]
    return fights[0] if fights else None


async def fetch_fight_boss_actors(
    client: httpx.AsyncClient, token: str, code: str, wcl_fight_id: int
) -> list[dict[str, Any]]:
    """Return the actual boss unit(s) for one fight, for plotting the boss's own position
    alongside players in the position-playback view.

    Matched via subType == "Boss" on this fight's own enemyNPCs, not by name against
    Fight.boss_name: confirmed against a live report that a fight's encounter/boss-slot name
    (e.g. "Midnight Falls") doesn't necessarily match the actual in-combat unit name(s) (e.g.
    "Termination Matrix"/"L'ura"), and some encounters have multiple boss-tagged units at once.
    A single-fight, single-purpose query, same rationale as fetch_fight_phase_data.
    """
    query = """
    query ($code: String!, $fightIDs: [Int]!) {
      reportData {
        report(code: $code) {
          masterData {
            actors {
              id
              name
              subType
            }
          }
          fights(fightIDs: $fightIDs) {
            enemyNPCs {
              id
            }
          }
        }
      }
    }
    """
    data = await graphql(
        client, token, query, {"code": code, "fightIDs": [wcl_fight_id]}
    )
    report = data["reportData"]["report"]
    fights = report["fights"]
    if not fights:
        return []
    enemy_ids = {npc["id"] for npc in fights[0]["enemyNPCs"]}
    return [
        {"id": a["id"], "name": a["name"]}
        for a in report["masterData"]["actors"]
        if a["id"] in enemy_ids and a.get("subType") == "Boss"
    ]


async def fetch_report_table(
    client: httpx.AsyncClient,
    token: str,
    code: str,
    data_type: str,
    fight_ids: list[int],
    target_id: int | None = None,
    hostility_type: str | None = None,
    filter_expression: str | None = None,
) -> dict[str, Any]:
    """Return the report's `table` JSON (e.g. per-target buff uptime) for one or more fights.

    Unlike `events`, a `table` aura entry's `bands` (`[{startTime, endTime}]`) reflect actual
    uptime within the queried window even if the buff was applied before it started: confirmed
    against the live API, an aura already active when the window opens still produces a band
    clipped to the window start, with no "applybuff" event required inside the range. This makes
    it the right tool for "was X active during this pull" as opposed to `events`, which only
    answers "did an apply/remove event happen during this pull".

    Per-target breakdown requires passing target_id and querying once per target: confirmed
    against the live API that omitting it collapses bands across every actor holding the buff
    into one combined timeline, with no per-actor field to split it back out.
    """
    query = """
    query ($code: String!, $dataType: TableDataType!, $fightIDs: [Int]!, $targetID: Int, $hostilityType: HostilityType, $filterExpression: String) {
      reportData {
        report(code: $code) {
          table(dataType: $dataType, viewBy: Target, fightIDs: $fightIDs, targetID: $targetID, hostilityType: $hostilityType, filterExpression: $filterExpression)
        }
      }
    }
    """
    data = await graphql(
        client,
        token,
        query,
        {
            "code": code,
            "dataType": data_type,
            "fightIDs": fight_ids,
            "targetID": target_id,
            "hostilityType": hostility_type,
            "filterExpression": filter_expression,
        },
    )
    return data["reportData"]["report"]["table"]["data"]


async def fetch_player_details(
    client: httpx.AsyncClient, token: str, code: str, start_time: float, end_time: float
) -> dict[str, Any]:
    """Return per-role player rosters for a time window, with gear/talents/spec.

    Costs ~3 points flat regardless of the time window (dominated by combatant data size, not
    range) — cheap enough to call per-fight so loadout changes between pulls are captured
    accurately, confirmed against the live API.
    """
    query = """
    query ($code: String!, $startTime: Float!, $endTime: Float!) {
      reportData {
        report(code: $code) {
          playerDetails(startTime: $startTime, endTime: $endTime, includeCombatantInfo: true)
        }
      }
    }
    """
    data = await graphql(
        client,
        token,
        query,
        {"code": code, "startTime": start_time, "endTime": end_time},
    )
    return data["reportData"]["report"]["playerDetails"]["data"]["playerDetails"]


async def fetch_report_events(
    client: httpx.AsyncClient,
    token: str,
    code: str,
    data_type: str,
    start_time: float,
    end_time: float,
    filter_expression: str | None = None,
    include_resources: bool = False,
    hostility_type: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch all events of a given dataType across the whole report, paginating via
    nextPageTimestamp. Each event carries a `fight` field, so callers group by fight
    themselves rather than querying per-fight — one query per dataType per report is far
    cheaper than one per fight (confirmed against the live API: ~60 calls/report either way
    it's split, but per-fight multiplies fixed per-call overhead by fight count for no benefit).

    filter_expression uses WCL's query-string syntax (e.g. ability.name in ("A", "B")) — pass
    one for high-volume dataTypes like Buffs (a full raid's buff churn is 1M+ events; scoping
    to a handful of known ability names cuts that to a few dozen, confirmed against the live API).

    include_resources adds `hitPoints`/`maxHitPoints` (and other resource-bar fields) to each
    event, but only on events where WCL happened to sample the target's resources (roughly once
    per second per actor, confirmed against the live API) — not every damage event carries them.

    hostility_type ("Friendlies" | "Enemies") scopes by which side the event's *target* is on --
    e.g. "Friendlies" for Debuffs returns boss-applied debuffs on players (~10k/report, confirmed
    against the live API), a much smaller and more relevant set than unfiltered Buffs.
    """
    query = """
    query ($code: String!, $dataType: EventDataType!, $startTime: Float!, $endTime: Float!, $filterExpression: String, $includeResources: Boolean, $hostilityType: HostilityType) {
      reportData {
        report(code: $code) {
          events(dataType: $dataType, startTime: $startTime, endTime: $endTime, filterExpression: $filterExpression, includeResources: $includeResources, hostilityType: $hostilityType) {
            data
            nextPageTimestamp
          }
        }
      }
    }
    """
    events: list[dict[str, Any]] = []
    cursor = start_time
    while cursor is not None:
        data = await graphql(
            client,
            token,
            query,
            {
                "code": code,
                "dataType": data_type,
                "startTime": cursor,
                "endTime": end_time,
                "filterExpression": filter_expression,
                "includeResources": include_resources,
                "hostilityType": hostility_type,
            },
        )
        page = data["reportData"]["report"]["events"]
        # WCL returns `data: null` (rather than an empty list) for some empty pages, confirmed
        # against the live API on a report with no matching events for the requested window.
        events.extend(page["data"] or [])
        cursor = page["nextPageTimestamp"]
    return events
