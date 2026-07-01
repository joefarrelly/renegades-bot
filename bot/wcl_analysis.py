"""Turns raw Warcraft Logs events into the per-fight analysis dict stored on Fight.analysis.

Events only carry `abilityGameID`/`killingAbilityGameID`, not a resolved name, so the caller
(bot/cogs/logs.py) must annotate each event with `ability_name` (and deaths with
`killing_ability_name`) using the report's `masterData.abilities` id->name map before calling
`analyze_fight`. Verified against a real ingested report on 2026-07-01.
"""

import re
from collections import defaultdict
from typing import Any

from bot.wcl_cooldowns import CLASS_COOLDOWNS, DEFENSIVE_BUFF_NAMES, POTION_ITEM_NAMES

DEATH_WINDOW_MS = 15_000
AVOIDABLE_HIT_THRESHOLD = 2
AVOIDABLE_RAID_FRACTION = 0.3
MAX_DETAILED_DEATHS = (
    10  # rich per-death breakdown only for the first N deaths of a pull
)


def _spaced_class_name(sub_type: str | None) -> str | None:
    """WCL reports class as e.g. "DeathKnight"; CLASS_COOLDOWNS keys use "Death Knight"."""
    if not sub_type:
        return sub_type
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", sub_type)


def build_actor_lookup(actors: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    return {
        a["id"]: {"name": a["name"], "class": _spaced_class_name(a.get("subType"))}
        for a in actors
    }


def _ability_name(event: dict[str, Any]) -> str:
    return event.get("ability_name") or "Unknown Ability"


def _lookup_cooldown(wow_class: str | None, name: str) -> dict[str, object] | None:
    for cd in CLASS_COOLDOWNS.get(wow_class or "", []):
        if cd["name"] == name:
            return cd
    return None


def _damage_in_window(
    damage_taken: list[dict[str, Any]],
    target_id: int,
    window_start: int,
    window_end: int,
) -> list[dict[str, Any]]:
    return [
        e
        for e in damage_taken
        if e["targetID"] == target_id and window_start <= e["timestamp"] <= window_end
    ]


def _looks_avoidable(
    by_ability: dict[str, dict[str, int]],
    damage_taken: list[dict[str, Any]],
    window_start: int,
    window_end: int,
) -> bool:
    """Heuristic: this player took repeated hits from an ability most of the raid avoided."""
    total_players = len(
        {
            e["targetID"]
            for e in damage_taken
            if window_start <= e["timestamp"] <= window_end
        }
    )
    if total_players == 0:
        return False
    for ability_name, stats in by_ability.items():
        if stats["hits"] < AVOIDABLE_HIT_THRESHOLD:
            continue
        hit_targets = {
            e["targetID"]
            for e in damage_taken
            if _ability_name(e) == ability_name
            and window_start <= e["timestamp"] <= window_end
        }
        if len(hit_targets) / total_players <= AVOIDABLE_RAID_FRACTION:
            return True
    return False


def _build_buff_intervals(
    buffs: list[dict[str, Any]],
) -> dict[tuple[int, str], list[tuple[int, int | None]]]:
    """(targetID, ability_name) -> [(applied_ts, removed_ts_or_None), ...]."""
    intervals: dict[tuple[int, str], list[tuple[int, int | None]]] = defaultdict(list)
    open_applies: dict[tuple[int, str], int] = {}
    for event in sorted(buffs, key=lambda e: e["timestamp"]):
        key = (event["targetID"], _ability_name(event))
        if event["type"] == "applybuff":
            open_applies[key] = event["timestamp"]
        elif event["type"] == "removebuff":
            start = open_applies.pop(key, None)
            if start is not None:
                intervals[key].append((start, event["timestamp"]))
    for key, start in open_applies.items():
        intervals[key].append((start, None))
    return intervals


def _active_buffs_at(
    intervals: dict[tuple[int, str], list[tuple[int, int | None]]],
    target_id: int,
    ts: int,
) -> list[str]:
    active = []
    for name in DEFENSIVE_BUFF_NAMES:
        for start, end in intervals.get((target_id, name), []):
            if start <= ts and (end is None or ts <= end):
                active.append(name)
                break
    return active


def _buff_events_in_window(
    buffs: list[dict[str, Any]], target_id: int, window_start: int, window_end: int
) -> list[dict[str, Any]]:
    return [
        b
        for b in buffs
        if b["targetID"] == target_id
        and b["type"] in ("applybuff", "removebuff")
        and window_start <= b["timestamp"] <= window_end
    ]


def _unused_cooldowns(
    wow_class: str | None, source_casts: list[dict[str, Any]], death_ts: int
) -> list[dict[str, object]]:
    """Defensive cooldowns that were off cooldown (or never used) at time of death."""
    available = []
    for cd in CLASS_COOLDOWNS.get(wow_class or "", []):
        if cd["kind"] != "defensive":
            continue
        last_cast_ts = None
        for cast in source_casts:
            if cast["timestamp"] > death_ts:
                break
            if _ability_name(cast) == cd["name"]:
                last_cast_ts = cast["timestamp"]
        cooldown_ms = int(cd["cooldown_seconds"]) * 1000
        if last_cast_ts is None:
            available.append({"name": cd["name"], "unused_for_ms": death_ts})
            continue
        elapsed = death_ts - last_cast_ts
        if elapsed >= cooldown_ms:
            available.append({"name": cd["name"], "unused_for_ms": elapsed})
    return available


def analyze_fight(
    actors: list[dict[str, Any]],
    deaths: list[dict[str, Any]],
    damage_taken: list[dict[str, Any]],
    casts: list[dict[str, Any]],
    buffs: list[dict[str, Any]],
) -> dict[str, Any]:
    actor_lookup = build_actor_lookup(actors)

    casts_by_source: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for cast in casts:
        casts_by_source[cast["sourceID"]].append(cast)
    for source_casts in casts_by_source.values():
        source_casts.sort(key=lambda e: e["timestamp"])

    buff_intervals = _build_buff_intervals(buffs)

    # First MAX_DETAILED_DEATHS deaths (chronologically) get the full breakdown; a wipe can
    # cascade into a dozen+ deaths after the first, which aren't as useful to analyze in depth.
    deaths_sorted = sorted(deaths, key=lambda d: d["timestamp"])

    death_entries = []
    for i, death in enumerate(deaths_sorted):
        target_id = death["targetID"]
        actor = actor_lookup.get(target_id)
        if actor is None:
            continue

        death_ts = death["timestamp"]
        entry = {
            "player": actor["name"],
            "class": actor.get("class"),
            "timestamp_ms": death_ts,
            "killing_ability": death.get("killing_ability_name") or "Unknown Ability",
        }

        if i < MAX_DETAILED_DEATHS:
            window_start = death_ts - DEATH_WINDOW_MS
            hits = _damage_in_window(damage_taken, target_id, window_start, death_ts)

            by_ability: dict[str, dict[str, int]] = defaultdict(
                lambda: {"hits": 0, "total": 0}
            )
            for hit in hits:
                key = _ability_name(hit)
                by_ability[key]["hits"] += 1
                by_ability[key]["total"] += hit.get("amount", 0)

            # Damage hits (red in the UI) and defensive/external buff apply/remove events
            # (green) merged into one chronological, left-to-right timeline ending at death —
            # shows not just what hit them, but whether/when they popped a cooldown in response.
            buff_events = _buff_events_in_window(
                buffs, target_id, window_start, death_ts
            )
            timeline = [
                {
                    "kind": "damage",
                    "label": _ability_name(hit),
                    "amount": hit.get("amount", 0),
                    "seconds_before_death": round(
                        (death_ts - hit["timestamp"]) / 1000, 1
                    ),
                }
                for hit in hits
            ] + [
                {
                    "kind": "buff_applied"
                    if b["type"] == "applybuff"
                    else "buff_removed",
                    "label": _ability_name(b),
                    "amount": None,
                    "seconds_before_death": round(
                        (death_ts - b["timestamp"]) / 1000, 1
                    ),
                }
                for b in buff_events
            ]
            timeline.sort(key=lambda e: -e["seconds_before_death"])

            entry.update(
                {
                    "timeline": timeline,
                    "likely_avoidable": _looks_avoidable(
                        by_ability, damage_taken, window_start, death_ts
                    ),
                    "available_cooldowns": _unused_cooldowns(
                        actor.get("class"),
                        casts_by_source.get(target_id, []),
                        death_ts,
                    ),
                    "active_defensive_buffs": _active_buffs_at(
                        buff_intervals, target_id, death_ts
                    ),
                }
            )

        death_entries.append(entry)

    raid_cooldown_usage = []
    potion_usage = []
    for cast in casts:
        source = actor_lookup.get(cast["sourceID"])
        if source is None:
            continue
        name = _ability_name(cast)
        cd = _lookup_cooldown(source.get("class"), name)
        if cd and cd["kind"] == "raid":
            raid_cooldown_usage.append(
                {
                    "player": source["name"],
                    "class": source.get("class"),
                    "ability": name,
                    "timestamp_ms": cast["timestamp"],
                }
            )
        if name in POTION_ITEM_NAMES:
            potion_usage.append(
                {
                    "player": source["name"],
                    "class": source.get("class"),
                    "item": name,
                    "timestamp_ms": cast["timestamp"],
                }
            )

    return {
        "deaths": death_entries,
        "raid_cooldown_usage": raid_cooldown_usage,
        "potion_usage": potion_usage,
    }
