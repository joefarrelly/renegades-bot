"""wowaudit Public API client: https://wowaudit.com/api

Auth is a single team-scoped API key, sent as a raw Authorization header value (no "Bearer"
prefix: confirmed against the curl example wowaudit's own docs page generates for a key).
"""

import re
from typing import Any

import httpx

from web.config import settings

BASE_URL = "https://wowaudit.com/v1"


def _headers() -> dict[str, str]:
    return {"Authorization": settings.wowaudit_api_key, "Accept": "application/json"}


def slugify_realm(realm: str) -> str:
    """Converts wowaudit's display-name realm (e.g. "Kor'gall", "Aggra (Português)") into
    Blizzard's URL-slug format, confirmed against the live API: lowercase, apostrophes and
    parentheses stripped, whitespace collapsed to hyphens: everything else (including
    diacritics, which Blizzard's own slugs keep rather than transliterate) left as-is.
    """
    slug = realm.lower().replace("'", "").replace("(", "").replace(")", "")
    return re.sub(r"\s+", "-", slug.strip())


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


async def fetch_wishlists(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Return every character's current wowaudit wishlist state (GET /v1/wishlists) in one call:
    unlike /characters, this endpoint takes no per-character filter, so a caller wanting one
    character's state (see /admin/'s "Upload to wowaudit" preserve-recent-upload check) still
    fetches the whole team and looks its own character up locally.

    Each character is `{id, name, realm, instances: [{id, name, difficulties: [{difficulty,
    wishlist: {report_id, report_uploaded_at, updated_at, encounters}}]}]}` -- confirmed live
    (2026-08-18) against this team's own real data, not wowaudit's own example docs response,
    which shows a different `wishlists: [...]` named-configuration wrapper this app's team
    doesn't actually get back. `report_id`/`report_uploaded_at` are keyed by spec display name
    (e.g. "Shadow") and, confirmed live, identical across every difficulty/instance entry for a
    given spec: whichever report was uploaded most recently, full stop, not "whichever report
    backs this specific difficulty's numbers" (the `encounters` items/percentages underneath ARE
    kept genuinely separate per difficulty; only this metadata pair isn't). `report_uploaded_at`
    is also not literally "when POSTed to wowaudit" despite the name -- confirmed live it matches
    the underlying report's own creation/job-submission timestamp (Raidbots' `jobSubmitted`/QE
    Live's `timeCreated`) to the second, carried through from the report data itself. Not modeled
    any further here since only that nested `report_id`/`report_uploaded_at` pair is actually read
    (see web/routers/admin.py:_wowaudit_current_wishlist_state).
    """
    resp = await client.get(f"{BASE_URL}/wishlists", headers=_headers())
    resp.raise_for_status()
    return resp.json()["characters"]


class WishlistUploadRejectedError(Exception):
    """Raised by upload_wishlist_report when wowaudit responds 200 OK but `created` is False:
    confirmed live (2026-08-18) that wowaudit validates the *report's own* embedded character
    identity against `character_id`, separately from HTTP status -- a Raidbots report generated
    from a raw pasted SimC profile (as bot/raidbots_automation.py's paste-based automation
    submits, rather than Raidbots' own Armory-import flow) has no server/realm field anywhere in
    its data.json (confirmed live), so wowaudit can't match it to a character and always rejects
    it with `{"created": false, "base": ["Report character doesn't match"]}`. A QE Live report
    (browser-driven gear import, not a raw paste) doesn't hit this: confirmed live it uploads and
    shows up in wowaudit's UI correctly. Raising here (instead of returning the rejected body)
    means callers checking `resp.raise_for_status()` alone can't mistake this for success, the
    trap the first version of this client fell into.
    """


async def upload_wishlist_report(
    client: httpx.AsyncClient,
    *,
    report_id: str,
    character_id: int,
    character_name: str,
    configuration_name: str,
) -> dict[str, Any]:
    """Uploads one already-ingested report (a Raidbots Droptimizer report_id, or a QE Live
    upgradereport id -- wowaudit accepts both through this same endpoint) to wowaudit's own
    per-character wishlist (POST /v1/wishlists), so wowaudit's gearing/loot views reflect the
    same sim data this app already ingested. `character_id` is wowaudit's own numeric character
    id (`Raider.wowaudit_id`, see /admin/'s "Upload to wowaudit" button), not this app's Raider.id.

    `replace_manual_edits`/`clear_conduits` are always sent True: an officer-triggered upload
    should fully replace whatever a raider hand-edited on wowaudit's own wishlist page, not merge
    with it.

    Raises WishlistUploadRejectedError if wowaudit's response body has `created: false` despite
    a 200 OK: see that exception's docstring for why this happens for every Raidbots report our
    own paste-based automation currently produces.
    """
    resp = await client.post(
        f"{BASE_URL}/wishlists",
        json={
            "report_id": report_id,
            "character_id": character_id,
            "character_name": character_name,
            "configuration_name": configuration_name,
            "replace_manual_edits": True,
            "clear_conduits": True,
        },
        headers=_headers(),
    )
    resp.raise_for_status()
    data = resp.json()
    if not data.get("created"):
        errors = data.get("base") or [str(data)]
        raise WishlistUploadRejectedError("; ".join(errors))
    return data
