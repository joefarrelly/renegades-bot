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
_PROFILE_URL = (
    "https://{region}.api.blizzard.com"
    "/profile/wow/character/{realm}/{name}"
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


async def fetch_character_profile_summary(
    client: httpx.AsyncClient, token: str, realm: str, name: str
) -> dict | None:
    """Returns {"name", "level", "race_name", "class_name", "spec_name"} for the /admin/
    SimC-export tool, or None if the character isn't found. `spec_name` is None if Blizzard
    hasn't computed an active spec for this character yet.
    """
    url = _PROFILE_URL.format(
        region=settings.bnet_region, realm=realm, name=name.lower()
    )
    resp = await client.get(url, headers={"Authorization": f"Bearer {token}"})
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    data = resp.json()
    return {
        "name": data["name"],
        "level": data["level"],
        "race_name": data["race"]["name"],
        "class_name": data["character_class"]["name"],
        "spec_name": data.get("active_spec", {}).get("name"),
    }


async def fetch_character_equipment_full(
    client: httpx.AsyncClient, token: str, realm: str, name: str
) -> list[dict]:
    """Returns this character's equipped items for the /admin/ SimC-export tool, each as
    {"slot", "item_id", "name", "bonus_ids": <list[int]>, "gem_ids": <list[int]>,
    "enchant_id": <int | None>}. Kept separate from fetch_character_equipment above (used by the
    nightly RaiderCurrentGear sync, which only needs item_id/name/item_level/tier) since a SimC
    profile string additionally needs bonus/gem/enchant ids that sync has no use for.
    """
    url = _EQUIPMENT_URL.format(
        region=settings.bnet_region,
        realm=realm,
        name=name.lower(),
    )
    resp = await client.get(url, headers={"Authorization": f"Bearer {token}"})
    if resp.status_code == 404:
        return []
    resp.raise_for_status()
    items = []
    for entry in resp.json().get("equipped_items", []):
        enchantments = entry.get("enchantments", [])
        items.append(
            {
                "slot": entry["slot"]["type"],
                "item_id": entry["item"]["id"],
                "name": entry["name"],
                "bonus_ids": entry.get("bonus_list", []),
                "gem_ids": [
                    socket["item"]["id"]
                    for socket in entry.get("sockets", [])
                    if "item" in socket
                ],
                "enchant_id": enchantments[0]["enchantment_id"]
                if enchantments
                else None,
            }
        )
    return items
