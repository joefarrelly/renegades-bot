"""Syncs Blizzard's talent tree node ids to ability names, used to gate WCL cooldown analysis.

WCL's combatantInfo.talentTree entries carry a `nodeID` that matches Blizzard's Game Data API
talent tree node id exactly (confirmed against the live API: node 101096 in the Mistweaver tree
resolves to "Life Cocoon", matching a real Mistweaver's WCL talentTree entry for that node).
Node ids are unique across all specs, so one flat table covers every class/spec. Hero talent
trees aren't exposed by a discoverable Blizzard endpoint as of this writing and rarely carry
active defensives anyway, so hero-tree-only abilities just fall back to being treated as always
available (same as baseline abilities not gated by any talent at all).
"""

import logging
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from bot.blizzard import get_token
from bot.config import settings
from shared.database import AsyncSessionLocal
from shared.models import TalentNode

log = logging.getLogger(__name__)

_TALENT_TREE_INDEX_URL = (
    "https://{region}.api.blizzard.com/data/wow/talent-tree/index"
    "?namespace=static-{region}&locale=en_US"
)


async def _fetch_node_names(client: httpx.AsyncClient, token: str) -> dict[int, str]:
    headers = {"Authorization": f"Bearer {token}"}
    resp = await client.get(
        _TALENT_TREE_INDEX_URL.format(region=settings.bnet_region), headers=headers
    )
    resp.raise_for_status()
    trees = resp.json()["spec_talent_trees"]

    node_names: dict[int, str] = {}
    for tree_ref in trees:
        tree_resp = await client.get(tree_ref["key"]["href"], headers=headers)
        tree_resp.raise_for_status()
        tree = tree_resp.json()
        nodes = tree.get("class_talent_nodes", []) + tree.get("spec_talent_nodes", [])
        for node in nodes:
            for rank in node.get("ranks", []):
                name = (
                    rank.get("tooltip", {})
                    .get("talent", {})
                    .get("name", {})
                    .get("en_US")
                )
                if name:
                    node_names[node["id"]] = name
    return node_names


async def sync_talent_nodes() -> int:
    """Refresh the talent_nodes table from Blizzard. Returns the number of nodes stored."""
    token = await get_token()
    async with httpx.AsyncClient(timeout=30) as client:
        node_names = await _fetch_node_names(client, token)

    async with AsyncSessionLocal() as session:
        for node_id, ability_name in node_names.items():
            stmt = insert(TalentNode).values(node_id=node_id, ability_name=ability_name)
            stmt = stmt.on_conflict_do_update(
                index_elements=["node_id"], set_={"ability_name": ability_name}
            )
            await session.execute(stmt)
        await session.commit()

    log.info("Synced %d talent nodes", len(node_names))
    return len(node_names)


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
