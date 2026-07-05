"""Syncs Blizzard's talent tree node ids to ability names, used to gate WCL cooldown analysis --
and, separately, base cooldown values for every talent-tree ability of every class/spec, used
to auto-fill TrackedAbility.cooldown_seconds/ability_id.

WCL's combatantInfo.talentTree entries carry a `nodeID` that matches Blizzard's Game Data API
talent tree node id exactly (confirmed against the live API: node 101096 in the Mistweaver tree
resolves to "Life Cocoon", matching a real Mistweaver's WCL talentTree entry for that node).
Node ids are unique across all specs, so one flat table covers every class/spec. Hero talent
trees aren't exposed by a discoverable Blizzard endpoint as of this writing and rarely carry
active defensives anyway, so hero-tree-only abilities just fall back to being treated as always
available (same as baseline abilities not gated by any talent at all).

Each talent node's tooltip also carries a `spell_tooltip.cooldown` field (confirmed against the
live API, e.g. `{"en_US": "1 min cooldown"}`) -- static game data, not tied to any character, so
unlike the RenegadesExport addon (see addon/RenegadesExport/README.md) this covers every
class/spec without needing to log into (or even own) a character of that class. The addon
remains useful as a supplement for base/innate abilities that aren't part of the modern talent
tree at all, which this endpoint has no data for.

WCL's Casts events carry an `ability_icon` field for anything actually cast in a log, but that's
naturally unavailable for abilities this sync finds that have never been used in a pull yet.
Blizzard's per-spell media endpoint (`/data/wow/media/spell/{spellId}`, confirmed against the
live API) fills that gap: it returns a direct icon URL whose filename (e.g.
"ability_trueshot.jpg") matches the same convention wow.zamimg.com already serves, so it's
stored and displayed identically to a WCL-sourced icon (see _fetch_spell_icons).
"""

import asyncio
import logging
import math
import re
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from bot.blizzard import get_token
from bot.config import settings
from bot.tracked_abilities import (
    ExportedAbility,
    backfill_tracked_abilities,
    store_cooldown_export,
)
from shared.database import AsyncSessionLocal
from shared.models import TalentNode

log = logging.getLogger(__name__)

_TALENT_TREE_INDEX_URL = (
    "https://{region}.api.blizzard.com/data/wow/talent-tree/index"
    "?namespace=static-{region}&locale=en_US"
)
_SPELL_MEDIA_URL = (
    "https://{region}.api.blizzard.com/data/wow/media/spell/{spell_id}"
    "?namespace=static-{region}&locale=en_US"
)

# Bounds how many concurrent spell-media requests are in flight, so a sync with a few hundred
# new cooldowns doesn't fire that many requests at once.
_ICON_FETCH_CONCURRENCY = 10

# Matches spell_tooltip.cooldown text like "1 min cooldown" or "1.5 min cooldown" or
# "45 sec cooldown".
_COOLDOWN_TEXT = re.compile(r"(\d+(?:\.\d+)?)\s*(sec|min)\s*cooldown", re.IGNORECASE)

# Same threshold as RenegadesExport's MIN_COOLDOWN_SECONDS -- GCD-length "cooldowns" aren't
# useful for TrackedAbility tracking.
_MIN_COOLDOWN_SECONDS = 10


def _parse_cooldown_seconds(text: str) -> int | None:
    match = _COOLDOWN_TEXT.search(text)
    if not match:
        return None
    value = float(match.group(1))
    if match.group(2).lower() == "min":
        value *= 60
    return math.floor(value + 0.5)


async def _fetch_spell_icons(
    client: httpx.AsyncClient, token: str, spell_ids: set[int]
) -> dict[int, str]:
    """spellID -> icon filename (e.g. "ability_trueshot.jpg") via Blizzard's per-spell media
    endpoint, for spells that have never been cast in an ingested log (which is where an icon
    would normally come from, see bot.wcl_reanalyze.lookup_ability). A spell with no media
    (rare, e.g. very old data) is silently skipped rather than failing the whole sync.
    """
    headers = {"Authorization": f"Bearer {token}"}
    semaphore = asyncio.Semaphore(_ICON_FETCH_CONCURRENCY)

    async def fetch_one(spell_id: int) -> tuple[int, str | None]:
        async with semaphore:
            url = _SPELL_MEDIA_URL.format(
                region=settings.bnet_region, spell_id=spell_id
            )
            resp = await client.get(url, headers=headers)
            if resp.status_code != 200:
                return spell_id, None
            for asset in resp.json().get("assets", []):
                if asset.get("key") == "icon":
                    return spell_id, asset["value"].rsplit("/", 1)[-1]
            return spell_id, None

    results = await asyncio.gather(*(fetch_one(spell_id) for spell_id in spell_ids))
    return {spell_id: icon for spell_id, icon in results if icon}


async def _fetch_talent_data(
    client: httpx.AsyncClient, token: str
) -> tuple[dict[int, str], dict[int, ExportedAbility]]:
    headers = {"Authorization": f"Bearer {token}"}
    resp = await client.get(
        _TALENT_TREE_INDEX_URL.format(region=settings.bnet_region), headers=headers
    )
    resp.raise_for_status()
    trees = resp.json()["spec_talent_trees"]

    node_names: dict[int, str] = {}
    cooldowns: dict[int, ExportedAbility] = {}
    for tree_ref in trees:
        tree_resp = await client.get(tree_ref["key"]["href"], headers=headers)
        tree_resp.raise_for_status()
        tree = tree_resp.json()
        class_name = tree["playable_class"]["name"]["en_US"]
        spec_name = tree["playable_specialization"]["name"]["en_US"]
        nodes = tree.get("class_talent_nodes", []) + tree.get("spec_talent_nodes", [])
        for node in nodes:
            for rank in node.get("ranks", []):
                tooltip = rank.get("tooltip", {})
                name = tooltip.get("talent", {}).get("name", {}).get("en_US")
                if name:
                    node_names[node["id"]] = name

                spell_tooltip = tooltip.get("spell_tooltip", {})
                cooldown_text = spell_tooltip.get("cooldown", {}).get("en_US")
                spell = spell_tooltip.get("spell", {})
                spell_id = spell.get("id")
                spell_name = spell.get("name", {}).get("en_US")
                if cooldown_text and spell_id and spell_name:
                    seconds = _parse_cooldown_seconds(cooldown_text)
                    if seconds and seconds >= _MIN_COOLDOWN_SECONDS:
                        cooldowns[spell_id] = ExportedAbility(
                            name=spell_name,
                            cooldown_seconds=seconds,
                            ability_id=spell_id,
                            class_name=class_name,
                            spec_name=spec_name,
                        )

    icons = await _fetch_spell_icons(client, token, set(cooldowns))
    for spell_id, icon in icons.items():
        cooldowns[spell_id].icon = icon

    return node_names, cooldowns


async def sync_talent_nodes() -> tuple[int, int]:
    """Refresh the talent_nodes and ability_cooldown_exports tables from Blizzard, backfilling
    any already-tracked TrackedAbility missing a cooldown_seconds/ability_id in the process.
    Returns (node count, cooldowns synced).
    """
    token = await get_token()
    async with httpx.AsyncClient(timeout=30) as client:
        node_names, cooldowns = await _fetch_talent_data(client, token)

    async with AsyncSessionLocal() as session:
        for node_id, ability_name in node_names.items():
            stmt = insert(TalentNode).values(node_id=node_id, ability_name=ability_name)
            stmt = stmt.on_conflict_do_update(
                index_elements=["node_id"], set_={"ability_name": ability_name}
            )
            await session.execute(stmt)

        await store_cooldown_export(session, cooldowns)
        await backfill_tracked_abilities(session)
        await session.commit()

    log.info(
        "Synced %d talent nodes, %d ability cooldowns", len(node_names), len(cooldowns)
    )
    return len(node_names), len(cooldowns)


async def load_talent_node_names() -> dict[int, str]:
    """Return the full node id -> ability name table. Empty if it hasn't been synced yet."""
    async with AsyncSessionLocal() as session:
        rows = await session.execute(
            select(TalentNode.node_id, TalentNode.ability_name)
        )
        return dict(rows.all())


def player_talents_from_details(
    player_details: dict[str, list[dict[str, Any]]] | list, node_names: dict[int, str]
) -> dict[int, set[str]]:
    """actor id -> set of ability names this player is talented into, per stored player_details.

    WCL returns an empty list (not the usual {tanks, healers, dps} dict) for zero-duration
    filler fights with no roster.
    """
    if isinstance(player_details, list):
        return {}
    return {
        player["id"]: {
            node_names[t["nodeID"]]
            for t in player.get("combatantInfo", {}).get("talentTree", [])
            if t["nodeID"] in node_names
        }
        for role_players in player_details.values()
        for player in role_players
    }
