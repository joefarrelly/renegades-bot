"""Captures each roster member's full raw buff-aura table for a pull, and checks it against
officer-configured RequiredBuffGroup rows -- for /logs/'s Buffs tab (see web/routers/logs.py),
which replaces the old /check_buffs Discord command.
"""

import asyncio
from collections import defaultdict
from typing import Any

import httpx

from bot.wcl_analysis import actors_from_player_details, build_actor_lookup
from bot.wcl_client import fetch_report_table


async def capture_buff_tables(
    client: httpx.AsyncClient,
    token: str,
    report_code: str,
    wcl_fight_id: int,
    player_details: dict | list,
) -> list[dict[str, Any]]:
    """Fetches every roster member's full buff-aura table (guid + bands) for this pull via WCL's
    `table` query, one call per roster member (real API points, confirmed ~1 point/player).

    Not scoped to only currently-configured RequiredBuffGroup ability ids: a per-target `table`
    call already returns the player's entire aura table regardless of any filter (see
    fetch_report_table's own docstring on filterExpression + targetID silently returning
    nothing), so there's no cost saving to filtering, and storing it unfiltered means a
    RequiredBuffGroup added later can be checked retroactively against this pull with no further
    WCL calls.

    Called from bot/cogs/logs.py right after a pull is ingested, so /logs/'s Buffs tab never
    makes a live WCL call on a pull that's already been through ingestion. Also called on-demand
    as a fallback for pulls ingested before this existed (see web/routers/logs.py).
    """
    actors = actors_from_player_details(player_details)
    actor_lookup = build_actor_lookup(actors)
    if not actor_lookup:
        return []

    tables = await asyncio.gather(
        *(
            fetch_report_table(
                client,
                token,
                report_code,
                "Buffs",
                [wcl_fight_id],
                target_id=actor_id,
                hostility_type="Friendlies",
            )
            for actor_id in actor_lookup
        )
    )
    return [
        {
            "actor_id": actor_id,
            "auras": [
                {"guid": aura["guid"], "bands": aura.get("bands") or []}
                for aura in (table.get("auras") or [])
            ],
        }
        for actor_id, table in zip(actor_lookup, tables, strict=True)
    ]


def missing_buffs_for_fight(
    boss_id: int | None,
    tier_id: int | None,
    buff_tables: list[dict[str, Any]] | None,
    player_details: dict | list,
    buff_groups: list[dict[str, Any]],
) -> list[dict[str, Any]] | None:
    """For each RequiredBuffGroup applicable to this boss (boss_id/tier_id both None, boss_id
    matches, or tier_id matches), which roster members never picked up any buff from that
    group's ability_ids this pull. Returns None if there's no captured buff data or roster to
    check against.

    Pure/local: everything it needs (buff_tables, player_details) is already stored on
    FightRawEvents, so this can run in bot/cogs/logs.py at ingestion, bot/wcl_reanalyze.py's
    zero-API-cost reanalyze pass, and web/routers/logs.py's Buffs tab alike, with no WCL calls.

    buff_groups is a list of plain dicts (label/ability_ids/boss_id/tier_id), not
    RequiredBuffGroup ORM rows, so callers can pass either freshly queried rows or a shared
    cached list.
    """
    if not buff_tables:
        return None

    actors = actors_from_player_details(player_details)
    actor_lookup = build_actor_lookup(actors)
    if not actor_lookup:
        return None

    applicable = [
        g
        for g in buff_groups
        if (g["boss_id"] is None and g["tier_id"] is None)
        or (g["boss_id"] is not None and g["boss_id"] == boss_id)
        or (g["tier_id"] is not None and g["tier_id"] == tier_id)
    ]
    if not applicable:
        return []

    buffed_by_ability: dict[int, set[int]] = defaultdict(set)
    for entry in buff_tables:
        actor_id = entry["actor_id"]
        if actor_id not in actor_lookup:
            continue
        for aura in entry["auras"]:
            if aura.get("bands"):
                buffed_by_ability[aura["guid"]].add(actor_id)

    groups = []
    for group in applicable:
        group_buffed_ids: set[int] = set()
        for ability_id in group["ability_ids"]:
            group_buffed_ids |= buffed_by_ability[ability_id]
        missing = sorted(
            (
                {"name": info["name"], "class": info["class"]}
                for actor_id, info in actor_lookup.items()
                if actor_id not in group_buffed_ids
            ),
            key=lambda p: p["name"],
        )
        groups.append({"label": group["label"], "missing": missing})

    return groups
