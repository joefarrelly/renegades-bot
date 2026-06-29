"""Shared Blizzard API helpers used by both kill and mount sync."""

from base64 import b64encode

import httpx

from bot.config import settings

BNET_TOKEN_URL = "https://oauth.battle.net/token"
_COLLECTIONS_URL = (
    "https://{region}.api.blizzard.com"
    "/profile/wow/character/{realm}/{name}/collections/mounts"
    "?namespace=profile-{region}&locale=en_US"
)


async def get_token() -> str:
    credentials = b64encode(
        f"{settings.bnet_client_id}:{settings.bnet_client_secret}".encode()
    ).decode()
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            BNET_TOKEN_URL,
            headers={"Authorization": f"Basic {credentials}"},
            data={"grant_type": "client_credentials"},
        )
        resp.raise_for_status()
        return resp.json()["access_token"]


async def fetch_character_mount_ids(
    client: httpx.AsyncClient, token: str, realm: str, name: str
) -> set[int]:
    """Return the set of Blizzard mount IDs collected by this character."""
    url = _COLLECTIONS_URL.format(
        region=settings.bnet_region,
        realm=realm,
        name=name.lower(),
    )
    try:
        resp = await client.get(url, headers={"Authorization": f"Bearer {token}"})
        if resp.status_code == 404:
            return set()
        resp.raise_for_status()
    except httpx.HTTPStatusError:
        return set()
    return {entry["mount"]["id"] for entry in resp.json().get("mounts", [])}
