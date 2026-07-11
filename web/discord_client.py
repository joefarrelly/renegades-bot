"""Discord REST API client for the web process, used only to auto-detect which Discord
member a wowaudit character belongs to via their Feedbacks channel permission overwrites --
the same detection `bot/cogs/roster.py`'s old `_link_via_channels` did over the gateway
cache, run here instead as one-off REST calls with the bot token, since the web process has
no gateway connection.
"""

import unicodedata
from typing import Any

import httpx

from web.config import settings

BASE_URL = "https://discord.com/api/v10"

VIEW_CHANNEL = 0x400
CATEGORY_CHANNEL_TYPE = 4
TEXT_CHANNEL_TYPE = 0
MEMBER_OVERWRITE_TYPE = 1


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bot {settings.discord_token}"}


def _ascii_lower(name: str) -> str:
    """Strip diacritics and lowercase; used to match channel names to characters."""
    return unicodedata.normalize("NFD", name).encode("ascii", "ignore").decode().lower()


async def _feedback_channels(client: httpx.AsyncClient) -> list[dict[str, Any]] | None:
    """Return every text channel under the Feedbacks category, or None if that category
    doesn't exist.
    """
    resp = await client.get(
        f"{BASE_URL}/guilds/{settings.discord_guild_id}/channels", headers=_headers()
    )
    resp.raise_for_status()
    channels = resp.json()

    category = next(
        (
            c
            for c in channels
            if c["type"] == CATEGORY_CHANNEL_TYPE
            and c["name"] == settings.discord_raider_category
        ),
        None,
    )
    if category is None:
        return None

    return [
        c
        for c in channels
        if c["type"] == TEXT_CHANNEL_TYPE and c.get("parent_id") == category["id"]
    ]


def _has_view_access(channel: dict[str, Any], user_id: str) -> bool:
    return any(
        overwrite["type"] == MEMBER_OVERWRITE_TYPE
        and overwrite["id"] == user_id
        and int(overwrite["allow"]) & VIEW_CHANNEL
        for overwrite in channel.get("permission_overwrites", [])
    )


def _user_tag(user: dict[str, Any]) -> str:
    username = user["username"]
    discriminator = user.get("discriminator", "0")
    # Modern (post-migration) accounts have discriminator "0" and a unique username; legacy
    # accounts that never migrated still need the old "name#1234" tag to be unambiguous.
    return f"{username}#{discriminator}" if discriminator != "0" else username


async def fetch_user_tag(client: httpx.AsyncClient, discord_id: str) -> str | None:
    """Return a single Discord user's tag, or None if the id doesn't resolve. Only used for
    the manual-link fallback (a single one-off lookup, not a bulk N-at-once call) -- the
    Roster tab's display tags are cached on Raider.discord_tag and refreshed nightly from the
    bot's own gateway member cache instead (see bot/discord_tags.py), since GET /users/{id}
    shares a low-limit rate bucket that firing one request per linked raider on every page
    load tripped past ~10 linked raiders.
    """
    resp = await client.get(f"{BASE_URL}/users/{discord_id}", headers=_headers())
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    return _user_tag(resp.json())


async def find_feedback_channel_for_member(
    client: httpx.AsyncClient, discord_id: str
) -> str | None:
    """Return the name of the Feedbacks-category channel this Discord user has explicit
    view access to, or None if none is found (or the category doesn't exist) -- used to
    verify a manually-pasted Discord ID actually belongs to a raider's feedback channel
    before linking it.
    """
    channels = await _feedback_channels(client)
    if channels is None:
        return None
    channel = next((c for c in channels if _has_view_access(c, discord_id)), None)
    return channel["name"] if channel else None


async def find_feedback_channel_candidates(
    client: httpx.AsyncClient, character_name: str
) -> list[dict[str, Any]] | None:
    """Return the non-bot, non-officer Discord members with explicit access to the
    character's Feedbacks channel, or None if no matching category/channel exists.
    """
    channels = await _feedback_channels(client)
    if channels is None:
        return None

    target_name = _ascii_lower(character_name)
    channel = next(
        (c for c in channels if _ascii_lower(c["name"]) == target_name), None
    )
    if channel is None:
        return None

    member_ids = [
        overwrite["id"]
        for overwrite in channel.get("permission_overwrites", [])
        if overwrite["type"] == MEMBER_OVERWRITE_TYPE
        and int(overwrite["allow"]) & VIEW_CHANNEL
    ]

    officer_role_ids = settings.officer_role_id_set()
    candidates = []
    for user_id in member_ids:
        member_resp = await client.get(
            f"{BASE_URL}/guilds/{settings.discord_guild_id}/members/{user_id}",
            headers=_headers(),
        )
        if member_resp.status_code == 404:
            continue
        member_resp.raise_for_status()
        member = member_resp.json()
        if member["user"].get("bot"):
            continue
        if officer_role_ids.intersection(int(r) for r in member["roles"]):
            continue
        candidates.append({"id": user_id, "tag": _user_tag(member["user"])})

    return candidates
