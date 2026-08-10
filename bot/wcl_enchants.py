"""Checks each roster member's per-pull equipped gear against officer-configured
RequiredEnchant rows -- a section of /logs/'s Buffs tab, alongside the buff-aura checks in
bot/wcl_buffs.py.

Unlike buff-aura uptime, `permanentEnchant` is already present on the `combatantInfo.gear` data
WCL returns as part of `player_details`, itself already captured on every pull at ingestion for
other purposes (talents, roster). So this needs no extra WCL call and no capture/caching step:
missing_enchants_for_fight can run directly off already-stored FightRawEvents.player_details,
computed live on every tab open.

Off-hand items that can't be enchanted at all (caster held-in-off-hand items, shields) are
filtered out via `_is_non_enchantable_offhand` rather than reported missing: WCL's gear data omits
`permanentEnchant` for these exactly the same way it does for a real weapon someone forgot to
enchant, with no explicit "this slot can't be enchanted" field to tell the two apart. Confirmed
against every ingested pull to date: an icon filename containing "offhand" or "shield" predicts
`permanentEnchant`'s absence perfectly (1,689/1,689), and its absence when the filename doesn't
match predicts an enchant present just as perfectly (959/959) -- so it's a reliable proxy without
needing a live Blizzard item-data lookup per item id.

Gem/socket checking was considered for this same tab but shelved: WCL's `gear[].gems` only lists
filled sockets, with no way to tell "empty socket" apart from "no socket at all" (confirmed
against every ingested pull to date -- zero cases of an explicit empty `gems` list). A
bonus-ID-based socket count (raidbots' bonuses.json bonus ID -> socket count table) gets most of
the way there, but misses ~12% of real cases: crafted "Masterwork" items carry an innate socket
baked into the base item rather than granted by a bonus ID, so they'd be silently treated as
having zero expected sockets. Blizzard's character equipment API (bot/blizzard.py:
fetch_character_equipment_full) is the only source confirmed 100% accurate (its `sockets` array
reflects the full true socket list, innate or bonus-granted), but that's nightly-synced current
gear, not per-pull historical gear -- a different tradeoff than this tab's per-pull WCL data, left
for a future pass.
"""

from enum import IntEnum
from typing import Any

from bot.wcl_analysis import actors_from_player_details, build_actor_lookup

# WCL's combatantInfo.gear "slot" index per enchantable slot (standard WoW client inventory-slot
# order, confirmed against real ingested reports). "ring" and "weapon" each cover more than one
# actual slot: a ring-enchant requirement applies independently to both equipped rings, and
# "weapon" only checks whichever of main-hand/off-hand actually has an item equipped (`id != 0`),
# since a two-hander leaves the off-hand slot present but empty.
ENCHANT_SLOT_IDS: dict[str, list[int]] = {
    "head": [0],
    "shoulder": [2],
    "chest": [4],
    "feet": [7],
    "ring": [10, 11],
    "weapon": [15, 16],
}

# Human-readable name per ENCHANT_SLOT_IDS key: the single source of truth for /settings/'s slot
# dropdown and this module's own check-result labels, so the two never drift apart.
ENCHANT_SLOT_LABELS: dict[str, str] = {
    "head": "Head",
    "shoulder": "Shoulder",
    "chest": "Chest",
    "feet": "Feet",
    "ring": "Rings",
    "weapon": "Weapon",
}


class EnchantStatus(IntEnum):
    """A player's worst status across every item covering one RequiredEnchant's slot (e.g. both
    rings): RANK2 only if every covered item has a rank-2 enchant, WEAKER if every covered item
    has some enchant but at least one isn't rank-2 (a rank-1 enchant, or one WoW/the officer list
    doesn't recognize -- both read the same to a raider as "needs upgrading"), MISSING if at
    least one covered item has no enchant at all. Ordered worst-first so `min()` over a player's
    per-item statuses picks the right one to report.
    """

    MISSING = 0
    WEAKER = 1
    RANK2 = 2


def _is_non_enchantable_offhand(item: dict[str, Any]) -> bool:
    """True for an off-hand item that can never carry an enchant regardless of class/spec (a
    caster's held-in-off-hand item, or a shield) -- see this module's docstring for the icon-
    filename heuristic's confirmed accuracy. Only meaningful for slot 16: a main-hand item (slot
    15) is always a real, enchantable weapon.
    """
    icon = (item.get("icon") or "").lower()
    return "offhand" in icon or "shield" in icon


def _item_status(item: dict[str, Any], rank2_ids: set[int]) -> EnchantStatus:
    """A rank-1 enchant and an untracked one both read as WEAKER: rank1_enchant_ids only matters
    for what's shown in /settings/, not this classification (see RequiredEnchant's docstring).
    """
    enchant_id = item.get("permanentEnchant")
    if enchant_id is None:
        return EnchantStatus.MISSING
    if enchant_id in rank2_ids:
        return EnchantStatus.RANK2
    return EnchantStatus.WEAKER


def missing_enchants_for_fight(
    player_details: dict | list, enchant_groups: list[dict[str, Any]]
) -> list[dict[str, Any]] | None:
    """For each RequiredEnchant, which roster members are missing an enchant entirely and which
    have one weaker than rank 2 (see EnchantStatus), on the group's slot. Returns None if there's
    no roster to check against (mirrors bot/wcl_buffs.py:missing_buffs_for_fight's None/[]
    convention).

    enchant_groups is a list of plain dicts (slot/rank2_enchant_ids), not RequiredEnchant ORM
    rows, matching missing_buffs_for_fight's calling convention.
    """
    if isinstance(player_details, list):
        return None
    actors = actors_from_player_details(player_details)
    actor_lookup = build_actor_lookup(actors)
    if not actor_lookup:
        return None

    gear_by_actor: dict[int, list[dict[str, Any]]] = {
        player["id"]: player.get("combatantInfo", {}).get("gear", [])
        for role_players in player_details.values()
        for player in role_players
    }

    groups = []
    for group in enchant_groups:
        slot_ids = ENCHANT_SLOT_IDS[group["slot"]]
        rank2_ids = set(group["rank2_enchant_ids"])
        missing = []
        weaker = []
        for actor_id, info in actor_lookup.items():
            items = [
                item
                for item in gear_by_actor.get(actor_id, [])
                if item.get("slot") in slot_ids
                and item.get("id")
                and not (item.get("slot") == 16 and _is_non_enchantable_offhand(item))
            ]
            if not items:
                continue
            worst = min(_item_status(item, rank2_ids) for item in items)
            if worst == EnchantStatus.MISSING:
                missing.append({"name": info["name"], "class": info["class"]})
            elif worst == EnchantStatus.WEAKER:
                weaker.append({"name": info["name"], "class": info["class"]})
        groups.append(
            {
                "label": ENCHANT_SLOT_LABELS[group["slot"]],
                "missing": sorted(missing, key=lambda p: p["name"]),
                "weaker": sorted(weaker, key=lambda p: p["name"]),
            }
        )
    return groups
