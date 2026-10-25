"""Discord REST API client for the web process, which has no gateway connection of its own,
so everything here is one-off REST calls with the bot token. Used to auto-detect which Discord
member a wowaudit character belongs to via their Feedbacks channel permission overwrites (the
same detection `bot/cogs/roster.py`'s old `_link_via_channels` did over the gateway cache), and
to post/edit /quiz/'s live quiz messages.
"""

import asyncio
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


async def _request(
    client: httpx.AsyncClient, method: str, url: str, **kwargs: Any
) -> httpx.Response:
    """A plain `client.request` that retries once on a 429, honoring Discord's `Retry-After`
    header: defense in depth on top of _all_guild_members's own fix for the rate-limit issue
    this used to hit routinely (see that function's docstring). One retry is enough since
    Discord's bot-token rate limits reset on a short (~1s) window, not something that needs
    exponential backoff.
    """
    resp = await client.request(method, url, headers=_headers(), **kwargs)
    if resp.status_code == 429:
        retry_after = float(resp.json().get("retry_after", 1))
        await asyncio.sleep(retry_after)
        resp = await client.request(method, url, headers=_headers(), **kwargs)
    return resp


async def _get(client: httpx.AsyncClient, url: str, **kwargs: Any) -> httpx.Response:
    return await _request(client, "GET", url, **kwargs)


def _ascii_lower(name: str) -> str:
    """Strip diacritics and lowercase; used to match channel names to characters."""
    return unicodedata.normalize("NFD", name).encode("ascii", "ignore").decode().lower()


async def _feedback_channels(client: httpx.AsyncClient) -> list[dict[str, Any]] | None:
    """Return every text channel under the Feedbacks category, or None if that category
    doesn't exist.
    """
    resp = await _get(client, f"{BASE_URL}/guilds/{settings.discord_guild_id}/channels")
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


async def fetch_text_channels(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Return every text channel in the guild as {id, name}, sorted by Discord's own channel
    order: /quiz/'s channel picker.
    """
    resp = await _get(client, f"{BASE_URL}/guilds/{settings.discord_guild_id}/channels")
    resp.raise_for_status()
    channels = [c for c in resp.json() if c["type"] == TEXT_CHANNEL_TYPE]
    channels.sort(key=lambda c: c["position"])
    return [{"id": c["id"], "name": c["name"]} for c in channels]


async def post_message(
    client: httpx.AsyncClient, channel_id: str, payload: dict[str, Any]
) -> str:
    """Post a message to a channel and return its id. Raises httpx.HTTPStatusError on failure
    (e.g. 403 when the bot can't send in that channel)."""
    resp = await _request(
        client, "POST", f"{BASE_URL}/channels/{channel_id}/messages", json=payload
    )
    resp.raise_for_status()
    return resp.json()["id"]


async def edit_message(
    client: httpx.AsyncClient, channel_id: str, message_id: str, payload: dict[str, Any]
) -> None:
    """Edit one of the bot's own messages. Raises httpx.HTTPStatusError on failure."""
    resp = await _request(
        client,
        "PATCH",
        f"{BASE_URL}/channels/{channel_id}/messages/{message_id}",
        json=payload,
    )
    resp.raise_for_status()


def _user_tag(user: dict[str, Any]) -> str:
    username = user["username"]
    discriminator = user.get("discriminator", "0")
    # Modern (post-migration) accounts have discriminator "0" and a unique username; legacy
    # accounts that never migrated still need the old "name#1234" tag to be unambiguous.
    return f"{username}#{discriminator}" if discriminator != "0" else username


async def _all_guild_members(client: httpx.AsyncClient) -> dict[str, dict[str, Any]]:
    """Return {discord_id: member} for every member of the guild, paginated via GET
    /guilds/{id}/members (1000 per page, so 1 call for any guild this size) rather than one GET
    /users/{id} (or /members/{id}) call per member looked up: that per-member endpoint shares
    a tight rate-limit bucket that a channel with several member overwrites (let alone several
    Feedbacks channels in one "Link via feedback channel" click) can trip in a single burst
    (confirmed real). This listing endpoint is a separate, much higher-limit bucket, and every
    caller here only ever needs a handful of members out of the whole guild, so fetching the
    full roster once and looking members up locally is strictly cheaper than fetching exactly
    the ones needed, one request at a time.
    """
    members: dict[str, dict[str, Any]] = {}
    after = "0"
    while True:
        resp = await _get(
            client,
            f"{BASE_URL}/guilds/{settings.discord_guild_id}/members",
            params={"limit": 1000, "after": after},
        )
        resp.raise_for_status()
        page = resp.json()
        if not page:
            break
        for member in page:
            members[member["user"]["id"]] = member
        if len(page) < 1000:
            break
        after = page[-1]["user"]["id"]
    return members


async def fetch_all_guild_member_tags(client: httpx.AsyncClient) -> dict[str, str]:
    """Return {discord_id: tag} for every member of the guild: used by the web process's
    on-demand "Run nightly sync now" to refresh Raider.discord_tag without the gateway member
    cache bot/discord_tags.py's version relies on.
    """
    members = await _all_guild_members(client)
    return {user_id: _user_tag(m["user"]) for user_id, m in members.items()}


def _channel_member_candidates(
    channel: dict[str, Any],
    members_by_id: dict[str, dict[str, Any]],
    include_officers: bool = False,
) -> list[dict[str, Any]]:
    """Return the non-bot Discord members with explicit view access to a single Feedbacks
    channel, resolved entirely from the pre-fetched `members_by_id` (see _all_guild_members):
    no further API calls. Each candidate carries the channel's own id (`channel_id`) so callers
    can stamp it onto `Raider.feedback_channel_id` at link time, rather than re-deriving the
    channel by name (which breaks for a channel named after an alt/nickname) on every future
    notification, plus an `is_officer` flag.

    Officers are excluded unless `include_officers` is set: the auto-match path skips them so an
    officer lurking in someone else's channel can't cause a silent mislink, but the by-hand
    unclaimed-members picker includes them, since a raider who is also an officer would
    otherwise be unlinkable.
    """
    member_ids = [
        overwrite["id"]
        for overwrite in channel.get("permission_overwrites", [])
        if overwrite["type"] == MEMBER_OVERWRITE_TYPE
        and int(overwrite["allow"]) & VIEW_CHANNEL
    ]

    officer_role_ids = settings.officer_role_id_set()
    candidates = []
    for user_id in member_ids:
        member = members_by_id.get(user_id)
        if member is None:
            continue
        if member["user"].get("bot"):
            continue
        is_officer = bool(
            officer_role_ids.intersection(int(r) for r in member["roles"])
        )
        if is_officer and not include_officers:
            continue
        candidates.append(
            {
                "id": user_id,
                "tag": _user_tag(member["user"]),
                "channel_id": channel["id"],
                "is_officer": is_officer,
            }
        )

    return candidates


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

    members_by_id = await _all_guild_members(client)
    return _channel_member_candidates(channel, members_by_id)


async def find_unclaimed_feedback_members(
    client: httpx.AsyncClient,
    linked_discord_ids: set[str],
    include_officers: bool = False,
) -> list[dict[str, Any]]:
    """Return every non-bot Discord member with view access to any Feedbacks channel,
    excluding ids already linked to a raider. Used for picking a raider's Discord account by
    hand when "Link via feedback channel" can't resolve a single candidate (e.g. a channel
    with 2+ members, or one whose name doesn't match the character exactly). A member is only
    ever listed once even if they have access to more than one channel.

    When `include_officers` is set, officers are also included: those with a per-member
    overwrite on a Feedbacks channel keep that channel, and every other officer in the guild
    is appended with no channel (`channel_id`/`channel_name` None), since officers normally
    reach these channels through a role overwrite and so never show up as a per-member
    overwrite. Without this, a raider who is also an officer can't be linked from this picker
    at all.
    """
    channels = await _feedback_channels(client)
    if channels is None:
        return []

    members_by_id = await _all_guild_members(client)
    seen: dict[str, dict[str, Any]] = {}
    for channel in channels:
        for candidate in _channel_member_candidates(
            channel, members_by_id, include_officers
        ):
            if candidate["id"] in linked_discord_ids or candidate["id"] in seen:
                continue
            seen[candidate["id"]] = {**candidate, "channel_name": channel["name"]}

    if include_officers:
        officer_role_ids = settings.officer_role_id_set()
        for user_id, member in members_by_id.items():
            if user_id in linked_discord_ids or user_id in seen:
                continue
            if member["user"].get("bot"):
                continue
            if not officer_role_ids.intersection(int(r) for r in member["roles"]):
                continue
            seen[user_id] = {
                "id": user_id,
                "tag": _user_tag(member["user"]),
                "channel_id": None,
                "is_officer": True,
                "channel_name": None,
            }

    return sorted(
        seen.values(),
        key=lambda c: (
            c["channel_name"] is None,
            c["channel_name"] or "",
            c["tag"].lower(),
        ),
    )
