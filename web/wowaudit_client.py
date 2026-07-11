"""wowaudit Public API client: https://wowaudit.com/api

Auth is a single team-scoped API key, sent as a raw Authorization header value (no "Bearer"
prefix -- confirmed against the curl example wowaudit's own docs page generates for a key).
"""

from typing import Any

import httpx

from web.config import settings

BASE_URL = "https://wowaudit.com/v1"


def _headers() -> dict[str, str]:
    return {"Authorization": settings.wowaudit_api_key, "Accept": "application/json"}


async def fetch_upcoming_raids(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Return upcoming raid days (no signup/encounter detail), soonest first."""
    resp = await client.get(
        f"{BASE_URL}/raids",
        params={"include_past": "false"},
        headers=_headers(),
    )
    resp.raise_for_status()
    raids = resp.json()["raids"]
    return sorted(raids, key=lambda r: (r["date"], r["start_time"]))


async def fetch_raid_detail(client: httpx.AsyncClient, raid_id: int) -> dict[str, Any]:
    """Return a single raid's full detail, including per-character signups and encounters."""
    resp = await client.get(f"{BASE_URL}/raids/{raid_id}", headers=_headers())
    resp.raise_for_status()
    return resp.json()


async def fetch_characters(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Return every character wowaudit is tracking for this team (the real raid roster)."""
    resp = await client.get(f"{BASE_URL}/characters", headers=_headers())
    resp.raise_for_status()
    return resp.json()
