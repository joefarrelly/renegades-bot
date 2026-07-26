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
_EQUIPMENT_URL = (
    "https://{region}.api.blizzard.com"
    "/profile/wow/character/{realm}/{name}/equipment"
    "?namespace=profile-{region}&locale=en_US"
)

# Blizzard's slot enum for the 5 armor slots the class tier set can drop in -- see
# fetch_character_equipment's docstring.
_TIER_ARMOR_SLOTS = {"HEAD", "SHOULDER", "CHEST", "HANDS", "LEGS"}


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


async def fetch_character_equipment(
    client: httpx.AsyncClient, token: str, realm: str, name: str
) -> list[dict]:
    """Return this character's equipped items, each as {"slot": <Blizzard slot enum, e.g.
    "MAIN_HAND"/"FINGER_1">, "item_id": <int>, "name": <str>, "item_level": <int | None>,
    "tier": <bool>}. `name` comes straight off the equipment response (confirmed present on
    every entry, no second per-item lookup needed); `item_level` is under `level.value` when
    present. `tier` is whether the entry has a `set` key at all, restricted to the 5 armor slots
    the class tier set can actually drop in -- confirmed real that Blizzard also puts a `set` key
    on some non-tier items (e.g. a paired-ring bonus), so `"set" in entry` alone isn't enough,
    same issue and same fix as DroptimizerSim.results[].tier (see bot/raidbots_client.py).
    """
    url = _EQUIPMENT_URL.format(
        region=settings.bnet_region,
        realm=realm,
        name=name.lower(),
    )
    try:
        resp = await client.get(url, headers={"Authorization": f"Bearer {token}"})
        if resp.status_code == 404:
            return []
        resp.raise_for_status()
    except httpx.HTTPStatusError:
        return []
    return [
        {
            "slot": entry["slot"]["type"],
            "item_id": entry["item"]["id"],
            "name": entry["name"],
            "item_level": entry.get("level", {}).get("value"),
            "tier": "set" in entry and entry["slot"]["type"] in _TIER_ARMOR_SLOTS,
        }
        for entry in resp.json().get("equipped_items", [])
    ]
