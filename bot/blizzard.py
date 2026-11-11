"""Shared Blizzard API helpers used by both kill and mount sync."""

import datetime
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
_ENCOUNTERS_URL = (
    "https://{region}.api.blizzard.com"
    "/profile/wow/character/{realm}/{name}/encounters/raids"
    "?namespace=profile-{region}&locale=en_US"
)
_DUNGEON_ENCOUNTERS_URL = (
    "https://{region}.api.blizzard.com"
    "/profile/wow/character/{realm}/{name}/encounters/dungeons"
    "?namespace=profile-{region}&locale=en_US"
)
_MPLUS_PROFILE_URL = (
    "https://{region}.api.blizzard.com"
    "/profile/wow/character/{realm}/{name}/mythic-keystone-profile"
    "?namespace=profile-{region}&locale=en_US"
)
_ACHIEVEMENTS_STATISTICS_URL = (
    "https://{region}.api.blizzard.com"
    "/profile/wow/character/{realm}/{name}/achievements/statistics"
    "?namespace=profile-{region}&locale=en_US"
)
_QUESTS_COMPLETED_URL = (
    "https://{region}.api.blizzard.com"
    "/profile/wow/character/{realm}/{name}/quests/completed"
    "?namespace=profile-{region}&locale=en_US"
)
_ITEM_URL = (
    "https://{region}.api.blizzard.com"
    "/data/wow/item/{item_id}"
    "?namespace=static-{region}&locale=en_US"
)

# Blizzard's slot enum for the 5 armor slots the class tier set can drop in: see
# fetch_character_equipment_full's docstring.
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


async def fetch_character_profile_summary(
    client: httpx.AsyncClient, token: str, realm: str, name: str
) -> dict | None:
    """Returns {"name", "level", "race_name", "class_name", "spec_name", "equipped_item_level"}
    for the /admin/ SimC-export tool and the nightly gear-snapshot history
    (shared/models.py:RaiderGearSnapshot), or None if the character isn't found. `spec_name` is
    None if Blizzard hasn't computed an active spec for this character yet. `equipped_item_level`
    is Blizzard's own computed figure (matching the in-game character sheet), not a naive average
    recomputed from RaiderCurrentGear: avoids reimplementing Blizzard's own item-level weighting
    rules (e.g. two-handed weapons).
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
        "equipped_item_level": data.get("equipped_item_level"),
    }


async def fetch_character_last_login(
    client: httpx.AsyncClient, token: str, realm: str, name: str
) -> datetime.datetime | None:
    """When this character last logged in (the profile summary's `last_login_timestamp`), or
    None if the character isn't found, the request fails, or Blizzard omits the field. Blizzard
    only refreshes a character's profile data on login, so this is what tells the vault sync
    whether `quests/completed` reflects the current week yet (see
    bot/cogs/sync_vault.py:_played_since_reset). Swallows HTTP errors like the other vault-sync
    fetches, rather than raising like fetch_character_profile_summary.
    """
    url = _PROFILE_URL.format(
        region=settings.bnet_region, realm=realm, name=name.lower()
    )
    try:
        resp = await client.get(url, headers={"Authorization": f"Bearer {token}"})
        resp.raise_for_status()
    except httpx.HTTPStatusError:
        return None
    timestamp_ms = resp.json().get("last_login_timestamp")
    if timestamp_ms is None:
        return None
    return datetime.datetime.fromtimestamp(
        timestamp_ms / 1000, tz=datetime.timezone.utc
    )


async def fetch_character_equipment_full(
    client: httpx.AsyncClient, token: str, realm: str, name: str
) -> list[dict]:
    """Returns this character's equipped items, each as {"slot": <Blizzard slot enum, e.g.
    "MAIN_HAND"/"FINGER_1">, "item_id": <int>, "name": <str>, "item_level": <int | None>,
    "tier": <bool>, "bonus_ids": <list[int]>, "gem_ids": <list[int]>,
    "enchant_id": <int | None>, "venomforged": <bool>, "socket_count": <int>}. Used by both the
    nightly RaiderCurrentGear sync (item_id/name/
    item_level/tier) and SimC profile generation (bonus_ids/gem_ids/enchant_id, needed for an
    accurate sim: see shared/simc_profile.py), so both read off one Blizzard call instead of
    two. `name` comes straight off the equipment response (confirmed
    present on every entry, no second per-item lookup needed); `item_level` is under
    `level.value` when present. `tier` is whether the entry has a `set` key at all, restricted to
    the 5 armor slots the class tier set can actually drop in: confirmed real that Blizzard
    also puts a `set` key on some non-tier items (e.g. a paired-ring bonus), so `"set" in entry`
    alone isn't enough, same issue and same fix as DroptimizerSim.results[].tier (see
    bot/raidbots_client.py).

    `venomforged` is whether the item's `name_description.display_string` (the green subtitle
    line, e.g. "Heroic Ascendant Venomforged: Myth") contains "Venomforged", i.e. it has had the
    Venomforged upgrade applied. Confirmed against real characters that the subtitle is the only
    reliable signal: no bonus id is shared by every upgraded item (a crafted off hand carries a
    completely different bonus list), and "Venomcursed" in the same subtitle is an item property
    present both before and after the upgrade, not the upgrade itself.

    `socket_count` is the length of the item's `sockets` array, which has one entry per real
    socket (innate or bonus-granted), with an `"item"` key only once filled, so it counts empty
    sockets too. Unlike a bonus-id lookup it also catches a crafted item's innate socket.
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
    items: list[dict] = []
    for entry in resp.json().get("equipped_items", []):
        enchantments = entry.get("enchantments", [])
        items.append(
            {
                "slot": entry["slot"]["type"],
                "item_id": entry["item"]["id"],
                "name": entry["name"],
                "item_level": entry.get("level", {}).get("value"),
                "tier": "set" in entry and entry["slot"]["type"] in _TIER_ARMOR_SLOTS,
                "bonus_ids": entry.get("bonus_list", []),
                "gem_ids": [
                    socket["item"]["id"]
                    for socket in entry.get("sockets", [])
                    if "item" in socket
                ],
                "enchant_id": enchantments[0]["enchantment_id"]
                if enchantments
                else None,
                "venomforged": "Venomforged"
                in entry.get("name_description", {}).get("display_string", ""),
                "socket_count": len(entry.get("sockets", [])),
            }
        )
    return items


async def fetch_character_raid_encounters(
    client: httpx.AsyncClient, token: str, realm: str, name: str
) -> list[dict]:
    """Returns every raid boss encounter this character has ever engaged, across every
    expansion/instance/difficulty mode, as {"boss_name", "difficulty_type", "last_kill_timestamp"}
    (ms epoch, `None` if never killed at that difficulty). Raw and unfiltered: the caller is
    responsible for restricting this to the current season's bosses and a specific week's window
    (see shared/vault.py:current_week_start), since a raid boss can only earn loot/vault credit
    once per week thanks to the shared weekly lockout across difficulties, so `last_kill_timestamp`
    falling inside a given week's window reconstructs that week's kills exactly.
    """
    url = _ENCOUNTERS_URL.format(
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
    encounters: list[dict] = []
    for expansion in resp.json().get("expansions", []):
        for instance in expansion.get("instances", []):
            for mode in instance.get("modes", []):
                difficulty_type = mode.get("difficulty", {}).get("type")
                for enc in mode.get("progress", {}).get("encounters", []):
                    encounters.append(
                        {
                            "boss_name": enc["encounter"]["name"],
                            "difficulty_type": difficulty_type,
                            "last_kill_timestamp": enc.get("last_kill_timestamp"),
                        }
                    )
    return encounters


async def fetch_character_dungeon_encounters(
    client: httpx.AsyncClient, token: str, realm: str, name: str
) -> list[dict]:
    """Returns every dungeon encounter this character has ever engaged, across every
    expansion/instance/difficulty mode, as {"dungeon_name", "difficulty_type",
    "last_kill_timestamp"} (ms epoch, `None` if never killed at that difficulty). Same shape and
    same raw/unfiltered contract as fetch_character_raid_encounters, just under
    encounters/dungeons instead of encounters/raids: the caller is responsible for restricting
    this to the current season's Mythic+ rotation dungeons and a specific week's window (see
    bot/cogs/sync_vault.py:_dungeon_clears_this_week), used to credit Heroic/Normal/Mythic-0
    (non-keystone) dungeon clears toward the Great Vault's Mythic+ row alongside real keystone
    runs (shared/vault.py:ranked_mplus_row).
    """
    url = _DUNGEON_ENCOUNTERS_URL.format(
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
    encounters: list[dict] = []
    for expansion in resp.json().get("expansions", []):
        for instance in expansion.get("instances", []):
            dungeon_name = instance["instance"]["name"]
            for mode in instance.get("modes", []):
                difficulty_type = mode.get("difficulty", {}).get("type")
                for enc in mode.get("progress", {}).get("encounters", []):
                    encounters.append(
                        {
                            "dungeon_name": dungeon_name,
                            "difficulty_type": difficulty_type,
                            "last_kill_timestamp": enc.get("last_kill_timestamp"),
                        }
                    )
    return encounters


async def fetch_character_mplus_current_period(
    client: httpx.AsyncClient, token: str, realm: str, name: str
) -> list[dict]:
    """Returns every one of this character's Mythic+ runs for whichever weekly period is
    currently live, as {"dungeon_name", "keystone_level", "completed_timestamp"} (ms epoch). `[]`
    if the character has no runs this period. Despite the field's name
    (`current_period.best_runs`), this is NOT deduped to one entry per dungeon -- confirmed live
    (2026-08-21) against a real character with two separate completions of the same dungeon at
    the same level this period, distinguishable only by `completed_timestamp`/`duration`: unlike
    the season-scoped endpoint's `best_runs`, which really is one best-per-dungeon for the whole
    season, this one is every completed run in the period. That's actually what every caller here
    wants (Great Vault's slot mechanic ranks by the Nth-highest run overall, not per dungeon --
    see shared/vault.py:ranked_mplus_row), so no dedup is applied.

    Confirmed live (2026-08-21) that this endpoint is ALSO itself incomplete -- missing real,
    confirmed completions (cross-checked against raider.io, which sources primarily from its own
    in-game addon rather than this API) with no reliable pattern to the gaps. `completed_timestamp`
    exists specifically so the caller (bot/cogs/sync_vault.py:_merge_mplus_runs) can union this
    with raider.io's weekly runs (bot/raiderio_client.py:fetch_character_mplus_weekly_runs) and
    dedupe the overlap by (dungeon_name, completed_timestamp) rather than trusting either source
    alone. There is no way to retrieve this for a past period: Blizzard only exposes the *current*
    period here, so a caller wanting weekly history must snapshot this before the period rolls
    over at reset.
    """
    url = _MPLUS_PROFILE_URL.format(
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
    best_runs = resp.json().get("current_period", {}).get("best_runs", [])
    return [
        {
            "dungeon_name": run["dungeon"]["name"],
            "keystone_level": run["keystone_level"],
            "completed_timestamp": run["completed_timestamp"],
        }
        for run in best_runs
    ]


async def fetch_character_achievement_statistics(
    client: httpx.AsyncClient, token: str, realm: str, name: str
) -> dict:
    """Returns this character's raw achievements/statistics response (a distinct endpoint from
    the plain achievements one), or {} if the character isn't found or the request fails. A
    single ~110KB response feeds several parsers below (`delve_clears_from_statistics`,
    `crest_totals_from_statistics`), so callers fetch once and parse each. Every statistic in it
    is a lifetime running total, not scoped to any period: Blizzard doesn't reset these weekly.
    """
    url = _ACHIEVEMENTS_STATISTICS_URL.format(
        region=settings.bnet_region, realm=realm, name=name.lower()
    )
    try:
        resp = await client.get(url, headers={"Authorization": f"Bearer {token}"})
        if resp.status_code == 404:
            return {}
        resp.raise_for_status()
    except httpx.HTTPStatusError:
        return {}
    return resp.json()


_TOTAL_DELVES_STAT = "Total delves completed"
_KINDOJAN_KILLS_STAT = "Total Kindo'jan Kills"
_LABYRINTH_DELVES_NAME = "Kindo'jan's Labyrinth delves"
_KINDOJAN_KILLS_NAME = "Kindo'jan kills"


def delve_clears_from_statistics(statistics: dict) -> list[dict]:
    """Returns this character's lifetime per-delve clear counts for the current expansion's
    Delves statistics category, as {"name", "quantity"}. Confirmed via achievements/statistics:
    each individual delve has its own lifetime clear count and last_updated_timestamp under a
    "Delves" statistics category, subdivided by expansion (e.g. "The War Within", "Midnight");
    only the newest (last-listed) subcategory is used, since older-expansion delves aren't
    current-season vault-eligible content. The category also includes a "<expansion> delve
    completed the most" meta-stat (a duplicate of whichever real delve has the highest count,
    carrying a `description` field the real per-delve entries don't have): excluded so it
    doesn't double-count that delve's clears. The caller is responsible for delta-tracking a
    per-week baseline the same forward-only way Mythic+ vault progress is (see
    bot/cogs/sync_vault.py).

    Kindo'jan's Labyrinth (a multi-chamber "mega delve" added 2026-10-14) has no per-delve stat,
    so two more entries are appended:
    - `_LABYRINTH_DELVES_NAME`: the category's own "Total delves completed" minus every
      per-delve stat across all expansions. Per Wowhead, every 3 chambers completed is one
      delve credit; checked across the whole roster on 2026-10-19 that this gap is exactly
      that (0 for anyone who hadn't entered, 12 chambers -> 4, 30 -> 10). Preferred over
      chambers // 3 since it's what Blizzard actually awarded: one raider's 15 chambers only
      earned 4.
    - `_KINDOJAN_KILLS_NAME`: the end boss kill (`_KINDOJAN_KILLS_STAT`), its own World credit
      per Wowhead, not included in "Total delves completed" (that stat stops moving before the
      kill's timestamp). A full run (12 chambers + the kill) is 5 World credits, matching a
      raider's in-game World row; Wowhead's "4 per run" assumes 9 chambers, which is wrong.
    """
    delves_category = next(
        (c for c in statistics.get("categories", []) if c.get("name") == "Delves"),
        None,
    )
    if not delves_category or not delves_category.get("sub_categories"):
        return []
    per_delve_by_expansion = [
        [
            {"name": stat["name"], "quantity": int(stat["quantity"])}
            for stat in sub.get("statistics", [])
            if "description" not in stat
        ]
        for sub in delves_category["sub_categories"]
    ]
    current_expansion = per_delve_by_expansion[-1]
    totals = {
        stat["name"]: int(stat["quantity"])
        for stat in delves_category.get("statistics", [])
    }
    every_per_delve_clear = sum(
        stat["quantity"] for expansion in per_delve_by_expansion for stat in expansion
    )
    labyrinth_delves = totals.get(_TOTAL_DELVES_STAT, 0) - every_per_delve_clear
    return [
        *current_expansion,
        {"name": _LABYRINTH_DELVES_NAME, "quantity": max(labyrinth_delves, 0)},
        {"name": _KINDOJAN_KILLS_NAME, "quantity": totals.get(_KINDOJAN_KILLS_STAT, 0)},
    ]


# Season-specific statistic names, refreshed by hand each season (a new crest set gets new
# names, and Blizzard has no season-scoped currency endpoint): matched by name rather than
# statistic id, since the id also changes every season.
_HERO_CREST_STAT = "Hero Mistcrests earned"
_MYTH_CREST_STAT = "Myth Mistcrests earned"


def crest_totals_from_statistics(statistics: dict) -> dict[str, int]:
    """Returns this character's lifetime earned count for this season's Hero and Myth crests,
    as {"hero": int, "myth": int}; a key is omitted if Blizzard didn't list that statistic (e.g.
    a character with none of it yet, or `statistics` is {} after a failed fetch), so the caller
    can tell "unknown" from a real 0. Confirmed against a live character that Blizzard has no
    character currency endpoint at all, but achievements/statistics carries an "X Crests
    earned" lifetime counter per crest tier: it only ever goes up, so spending crests on
    upgrades doesn't lower it, and it includes uncapped one-time sources alongside the weekly-
    capped ones (Blizzard doesn't split the two). The weekly cap itself grows by a fixed amount
    per season week and unearned allowance carries over, so the caller compares this running
    total against a cumulative cap rather than tracking a per-week delta. The stat sits directly
    under the top-level "Character" category, but it's found by walking the whole tree so a
    Blizzard reshuffle of categories doesn't silently drop it.
    """
    wanted = {_HERO_CREST_STAT: "hero", _MYTH_CREST_STAT: "myth"}
    totals: dict[str, int] = {}
    pending = [statistics]
    while pending:
        node = pending.pop()
        for child in node.get("categories", []) + node.get("sub_categories", []):
            pending.append(child)
        for stat in node.get("statistics", []):
            key = wanted.get(stat.get("name"))
            if key is not None:
                totals[key] = int(stat["quantity"])
    return totals


async def fetch_character_completed_quest_ids(
    client: httpx.AsyncClient, token: str, realm: str, name: str
) -> set[int]:
    """Returns every quest id in this character's lifetime quests/completed list. Used to check
    weekly-repeatable quest completion (Meta Quests, Prey Hunts: see bot/cogs/sync_vault.py)
    against a fixed set of known quest ids for that content: a weekly-repeatable quest drops back
    out of this list at the next reset, but only once the character logs in after it (Blizzard
    refreshes profile data on login), so callers must check fetch_character_last_login first.
    Confirmed real caveats: entries carry no completion
    timestamp at all (just {id, name}), and Blizzard's own bug reports say this endpoint silently
    omits any quest that 404s against the separate quest-data endpoint: a confirmed permanent
    gap for some other weekly activities (Special Assignments) that this function's callers
    don't attempt to track for exactly that reason.
    """
    url = _QUESTS_COMPLETED_URL.format(
        region=settings.bnet_region, realm=realm, name=name.lower()
    )
    try:
        resp = await client.get(url, headers={"Authorization": f"Bearer {token}"})
        if resp.status_code == 404:
            return set()
        resp.raise_for_status()
    except httpx.HTTPStatusError:
        return set()
    return {q["id"] for q in resp.json().get("quests", [])}


def _item_tier_from_response(data: dict) -> bool:
    """Whether a plain `/data/wow/item/{id}` response's own item is a class tier-set piece --
    confirmed live that response's `preview_item.set` carries real itemSetId data (unlike the
    equipped-item response used by fetch_character_equipment_full, which needs no `preview_item`
    nesting). Restricted to the 5 armor slots the class tier set can actually drop in
    (`_TIER_ARMOR_SLOTS`), same rationale and same caveat as fetch_character_equipment_full's
    `tier` field: Blizzard also puts a `set` key on some non-tier items (e.g. a paired-ring
    bonus), so `"set" in preview_item` alone isn't enough.
    """
    return (
        "set" in data.get("preview_item", {})
        and data.get("inventory_type", {}).get("type") in _TIER_ARMOR_SLOTS
    )


async def fetch_item_tier(client: httpx.AsyncClient, token: str, item_id: int) -> bool:
    """Whether `item_id` is a class tier-set piece, via Blizzard's static Item API: unlike
    fetch_character_equipment_full above, this works for an item a character doesn't currently
    have equipped (e.g. a QE Live upgrade candidate). Only `tier` is resolved (a single call, no
    /media call for an icon) since every current caller already has name/icon from elsewhere (QE
    Live ingestion gets both from its own DOM scrape, see bot/qe_automation.py:scrape_upgrades_by_slot).
    """
    name_url = _ITEM_URL.format(region=settings.bnet_region, item_id=item_id)
    resp = await client.get(name_url, headers={"Authorization": f"Bearer {token}"})
    resp.raise_for_status()
    return _item_tier_from_response(resp.json())
