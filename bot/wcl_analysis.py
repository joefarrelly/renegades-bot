"""Turns raw Warcraft Logs events into the per-fight analysis dict stored on Fight.analysis.

Events only carry `abilityGameID`/`killingAbilityGameID`, not a resolved name, so the caller
(bot/cogs/logs.py) must annotate each event with `ability_name` (and deaths with
`killing_ability_name`) using the report's `masterData.abilities` id->name map before calling
`analyze_fight`. Verified against a real ingested report on 2026-07-01.
"""

import math
import re
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from statistics import median
from typing import Any

DEATH_WINDOW_MS = 10_000
# Spells that damage their own caster but WCL doesn't attribute to that caster's own actor id
# (sourceID == targetID, the usual self-inflicted signal -- see distinct_ability_names): instead
# these come through as sourceID -1 ("Environment"), the same bucket real unattributed boss
# ground-effect mechanics (pools, wells, fumes, ...) also use, so source alone can't tell them
# apart. A short, stable, hand-verified list rather than a source-based rule for exactly that
# reason -- confirmed against this guild's own ingested logs (see the PR that added this).
SELF_INFLICTED_ABILITY_IDS = {32409}  # Shadow Word: Death recoil
# How close a resource sample (from damage/healing events) has to be to a consumable cast to
# be trusted as "the HP they used it at": consumable casts don't carry their own resource
# snapshot, so this is always an approximation from the nearest sampled event.
HP_SAMPLE_MAX_GAP_MS = 5_000


def spaced_class_name(sub_type: str | None) -> str | None:
    """WCL reports class as e.g. "DeathKnight"; TrackedAbility.wow_class uses "Death Knight"."""
    if not sub_type:
        return sub_type
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", sub_type)


def build_actor_lookup(actors: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    return {
        a["id"]: {"name": a["name"], "class": spaced_class_name(a.get("subType"))}
        for a in actors
    }


def actors_from_player_details(player_details: dict | list) -> list[dict[str, Any]]:
    """analyze_fight/build_actor_lookup expect masterData.actors shape ({id, name, subType});
    derive it from the per-fight roster already embedded in stored player_details.

    WCL returns an empty list (not the usual {tanks, healers, dps} dict) for zero-duration
    filler fights with no roster: treat that as an empty actor list.
    """
    if isinstance(player_details, list):
        return []
    return [
        {"id": player["id"], "name": player["name"], "subType": player["type"]}
        for role_players in player_details.values()
        for player in role_players
    ]


def _ability_name(event: dict[str, Any]) -> str:
    return event.get("ability_name") or "Unknown Ability"


def _lookup_cooldown(
    class_cooldowns: list[dict[str, Any]], name: str
) -> dict[str, Any] | None:
    for cd in class_cooldowns:
        if cd["name"] == name:
            return cd
    return None


def _events_for_target_in_window(
    events: list[dict[str, Any]],
    target_id: int,
    window_start: int,
    window_end: int,
) -> list[dict[str, Any]]:
    return [
        e
        for e in events
        if e["targetID"] == target_id and window_start <= e["timestamp"] <= window_end
    ]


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
    defensive_buff_names: set[str],
) -> list[str]:
    active = []
    for name in defensive_buff_names:
        for start, end in intervals.get((target_id, name), []):
            if start <= ts and (end is None or ts <= end):
                active.append(name)
                break
    return active


def _group_consecutive_heals(timeline: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse runs of consecutive heal/absorb entries into one `heal_group` entry (a list of
    the individual events, still tagged "heal" or "absorb"), so the UI can render them as a
    single collapsed row inline between the surrounding damage/buff events rather than as a
    full-width row per tick.
    """
    grouped: list[dict[str, Any]] = []
    heal_run: list[dict[str, Any]] = []
    for event in timeline:
        if event["kind"] in ("heal", "absorb"):
            heal_run.append(event)
            continue
        if heal_run:
            grouped.append({"kind": "heal_group", "heals": heal_run})
            heal_run = []
        grouped.append(event)
    if heal_run:
        grouped.append({"kind": "heal_group", "heals": heal_run})
    return grouped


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


def _hp_pct(event: dict[str, Any]) -> int | None:
    return (
        round(100 * event["hitPoints"] / event["maxHitPoints"])
        if event.get("maxHitPoints")
        else None
    )


def build_hp_samples_by_actor(
    *event_lists: list[dict[str, Any]],
) -> dict[int, tuple[list[int], list[int]]]:
    """targetID -> (sorted timestamps, parallel hp_pct values), from any event carrying a
    resource snapshot. Used to approximate a player's HP at a moment (e.g. a healthstone cast)
    that doesn't carry its own resource sample: WCL only samples roughly once/sec/actor.
    """
    raw: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for events in event_lists:
        for event in events:
            hp_pct = _hp_pct(event)
            if hp_pct is not None:
                raw[event["targetID"]].append((event["timestamp"], hp_pct))
    return {
        target_id: tuple(zip(*sorted(samples), strict=True))
        for target_id, samples in raw.items()
    }


def _nearest_hp_pct(hp_samples: tuple[list[int], list[int]], ts: int) -> int | None:
    """HP% from the sample closest to ts, or None if the nearest is too far away to trust."""
    timestamps, hp_pcts = hp_samples
    if not timestamps:
        return None
    idx = bisect_left(timestamps, ts)
    candidates = [i for i in (idx - 1, idx) if 0 <= i < len(timestamps)]
    best_idx = min(candidates, key=lambda i: abs(timestamps[i] - ts))
    if abs(timestamps[best_idx] - ts) > HP_SAMPLE_MAX_GAP_MS:
        return None
    return hp_pcts[best_idx]


def build_debuff_intervals(
    debuffs: list[dict[str, Any]],
) -> dict[tuple[int, str], list[tuple[int, int | None]]]:
    """Same shape as _build_buff_intervals, but for boss-applied debuff events (type
    "applydebuff"/"removedebuff" rather than "applybuff"/"removebuff")."""
    normalized = [
        {
            **e,
            "type": "applybuff" if e["type"] == "applydebuff" else "removebuff",
        }
        for e in debuffs
        if e["type"] in ("applydebuff", "removedebuff")
    ]
    return _build_buff_intervals(normalized)


def build_debuff_intervals_by_id(
    debuffs: list[dict[str, Any]],
) -> dict[tuple[int, int], list[tuple[int, int | None]]]:
    """Same as build_debuff_intervals, but keyed by (target_id, ability_id) instead of
    (target_id, ability_name): used for BossFlaggedAbility kind="heal_absorb" matching, since
    WCL can give two mechanically distinct debuffs the same display name (see BossFlaggedAbility's
    docstring for the avoidable_damage case this mirrors). Kept separate from
    build_debuff_intervals rather than changing its keying, since that function's other caller
    (dawn_crystal_violations) looks up by a hardcoded name, not an id.
    """
    intervals: dict[tuple[int, int], list[tuple[int, int | None]]] = defaultdict(list)
    open_applies: dict[tuple[int, int], int] = {}
    normalized = sorted(
        (e for e in debuffs if e["type"] in ("applydebuff", "removedebuff")),
        key=lambda e: e["timestamp"],
    )
    for event in normalized:
        key = (event["targetID"], event["abilityGameID"])
        if event["type"] == "applydebuff":
            open_applies[key] = event["timestamp"]
        elif event["type"] == "removedebuff":
            start = open_applies.pop(key, None)
            if start is not None:
                intervals[key].append((start, event["timestamp"]))
    for key, start in open_applies.items():
        intervals[key].append((start, None))
    return intervals


def active_debuffs_at(
    intervals: dict[tuple[int, int], list[tuple[int, int | None]]],
    target_id: int,
    ts: int,
    flagged: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every officer-flagged debuff (`flagged`, BossFlaggedAbility rows of kind "heal_absorb",
    each a {ability_id, name, icon} dict) active on `target_id` at `ts`: shown next to a
    healthstone/healing-potion use so officers can see it was popped while, say, a heal-absorb
    shield was still up. Matched by ability_id (icon already resolved and stored on the row at
    flag time), not name: see BossFlaggedAbility's docstring for why.
    """
    if not flagged:
        return []
    active = []
    for entry in flagged:
        spans = intervals.get((target_id, entry["ability_id"]), [])
        if any(start <= ts and (end is None or ts <= end) for start, end in spans):
            active.append(
                {
                    "name": entry["name"],
                    "ability_id": entry["ability_id"],
                    "icon": entry["icon"],
                }
            )
    return sorted(active, key=lambda d: d["name"])


def build_ability_icon_lookup(
    *event_lists: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """ability_name -> {ability_id, icon}, sourced from whichever annotated event list first
    mentions that ability. Covers cooldowns even when the death's own player never cast them
    this pull, since casts/buffs span the whole fight/report rather than just this player.
    """
    lookup: dict[str, dict[str, Any]] = {}
    for events in event_lists:
        for event in events:
            name = event.get("ability_name")
            if name and name not in lookup:
                lookup[name] = {
                    "ability_id": event.get("abilityGameID"),
                    "icon": event.get("ability_icon"),
                }
    return lookup


def _cooldown_status(
    class_cooldowns: list[dict[str, Any]],
    source_casts: list[dict[str, Any]],
    death_ts: int,
    gated_names: set[str],
    known_names: set[str],
    ability_icon_lookup: dict[str, dict[str, Any]],
    consumables: list[dict[str, Any]],
    hp_samples: tuple[list[int], list[int]],
) -> list[dict[str, object]]:
    """Every defensive cooldown/consumable relevant to this death: class defensives plus
    universal healthstone/healing-potion consumables, always included (not just the ones
    that happened to be off cooldown) so officers can see when something *was* used too.
    `available` flags whether it was off cooldown (or never used) at time of death.

    `class_cooldowns` is this player's class's TrackedAbility rows. Class cooldowns skip any
    gated behind a talent choice the player didn't take, per `gated_names` (every ability name
    Blizzard exposes as a talent node for any spec) and `known_names` (this player's own
    selected talent names). A cooldown absent from `gated_names` entirely is a baseline ability
    with nothing to gate, so it's never skipped on that basis. Healthstone/healing potions
    aren't class- or talent-gated: everyone can carry one.

    Healthstone/healing potions share Blizzard's "Potion" category cooldown, which in practice
    means at most one use per pull rather than a real elapsed-time cooldown: so they're
    single-use: available only if never cast this fight, regardless of how long ago.
    """
    tracked = [
        {
            "name": cd["name"],
            "cooldown_seconds": cd["cooldown_seconds"],
            "single_use": False,
            "ability_id": cd.get("ability_id"),
            "icon": cd.get("icon"),
        }
        for cd in class_cooldowns
        if cd["kind"] == "defensive"
        and (cd["name"] not in gated_names or cd["name"] in known_names)
    ]
    tracked += [
        {
            "name": c["name"],
            "cooldown_seconds": None,
            "single_use": True,
            "ability_id": c.get("ability_id"),
            "icon": c.get("icon"),
        }
        for c in consumables
        if c["kind"] in ("healthstone", "healing_potion")
    ]

    status = []
    for item in tracked:
        last_cast_ts = None
        for cast in source_casts:
            if cast["timestamp"] > death_ts:
                break
            if _ability_name(cast) == item["name"]:
                last_cast_ts = cast["timestamp"]
        # A consumable's own icon (captured once when it was added in /settings/) is preferred
        # over the per-fight lookup, since that lookup only sees abilities actually cast in
        # this specific pull: a consumable nobody used this pull would otherwise show blank.
        icon_info = ability_icon_lookup.get(item["name"], {})
        ability_id = item["ability_id"] or icon_info.get("ability_id")
        icon = item["icon"] or icon_info.get("icon")
        used_at_hp_pct = None
        if last_cast_ts is None:
            seconds_since_use = None
            available = True
        elif item["single_use"]:
            seconds_since_use = round((death_ts - last_cast_ts) / 1000, 1)
            available = False
            used_at_hp_pct = _nearest_hp_pct(hp_samples, last_cast_ts)
        elif item["cooldown_seconds"] is None:
            # No cooldown value set yet (e.g. bulk-added and not filled in via Edit): we
            # genuinely can't tell whether it's off cooldown, so don't guess; renders the same
            # as "still on cooldown" rather than risking a false "available" flag.
            seconds_since_use = round((death_ts - last_cast_ts) / 1000, 1)
            available = False
        else:
            elapsed = death_ts - last_cast_ts
            seconds_since_use = round(elapsed / 1000, 1)
            available = elapsed >= int(item["cooldown_seconds"]) * 1000
        status.append(
            {
                "name": item["name"],
                "seconds_since_use": seconds_since_use,
                "available": available,
                "ability_id": ability_id,
                "icon": icon,
                "used_at_hp_pct": used_at_hp_pct,
            }
        )
    return status


def analyze_fight(
    actors: list[dict[str, Any]],
    deaths: list[dict[str, Any]],
    damage_taken: list[dict[str, Any]],
    casts: list[dict[str, Any]],
    buffs: list[dict[str, Any]],
    talent_gated_names: set[str] | None = None,
    player_talents: dict[int, set[str]] | None = None,
    healing: list[dict[str, Any]] | None = None,
    tracked_abilities: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """talent_gated_names/player_talents are optional so this stays usable without a synced
     talent_nodes table; when omitted, no cooldown is treated as talent-gated (today's behavior).
     healing is optional/empty for fights ingested before it started being fetched.
     tracked_abilities is every officer-configured TrackedAbility row (bot/tracked_abilities.py)
    : class defensive/external/raid cooldowns (wow_class set) plus universal healthstone/
     healing/combat potions (wow_class None), each already carrying whatever ability_id/icon
     has self-healed onto it from being cast in any previously-ingested pull.

     Boss-applied Debuffs aren't taken here: BossFlaggedAbility (kind="heal_absorb") config can
     change after ingest, so which debuffs matter is resolved live per request in
     web/routers/logs.py, not baked into this stored analysis (same reasoning as avoidable
     damage: see bot/wcl_analysis.py:avoidable_damage_hits).
    """
    talent_gated_names = talent_gated_names or set()
    player_talents = player_talents or {}
    healing = healing or []
    tracked_abilities = tracked_abilities or []
    consumables = [a for a in tracked_abilities if a["wow_class"] is None]
    class_cooldowns_by_class: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for a in tracked_abilities:
        if a["wow_class"]:
            class_cooldowns_by_class[a["wow_class"]].append(a)
    defensive_buff_names = {
        a["name"] for a in tracked_abilities if a["kind"] in ("defensive", "external")
    }
    # WCL synthesizes a "fake" Casts event for every tick of a channeled ability (e.g.
    # Tranquility, Divine Hymn), alongside the one genuine cast: drop those so channels show
    # as a single cast rather than one entry per tick.
    casts = [c for c in casts if not c.get("fake")]
    actor_lookup = build_actor_lookup(actors)

    casts_by_source: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for cast in casts:
        casts_by_source[cast["sourceID"]].append(cast)
    for source_casts in casts_by_source.values():
        source_casts.sort(key=lambda e: e["timestamp"])

    buff_intervals = _build_buff_intervals(buffs)
    ability_icon_lookup = build_ability_icon_lookup(casts, buffs, damage_taken, healing)
    hp_samples_by_actor = build_hp_samples_by_actor(damage_taken, healing)

    deaths_sorted = sorted(deaths, key=lambda d: d["timestamp"])

    death_entries = []
    for death in deaths_sorted:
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
            "killing_ability_id": death.get("killingAbilityGameID"),
            "killing_ability_icon": death.get("killing_ability_icon"),
        }

        window_start = death_ts - DEATH_WINDOW_MS
        hits = _events_for_target_in_window(
            damage_taken, target_id, window_start, death_ts
        )
        # WCL's Healing dataType returns both real "heal" events and "absorbed" events (a
        # damage shield being consumed, e.g. Will of the Necropolis): kept separate since a
        # shield absorbing a hit isn't "healed up" (and has no hitPoints snapshot to show a
        # resulting HP% for). Pure-overheal heal ticks (amount 0) are dropped, not a useful
        # "were they healed up" signal.
        window_healing = _events_for_target_in_window(
            healing, target_id, window_start, death_ts
        )
        heals = [
            h
            for h in window_healing
            if h.get("type") == "heal" and h.get("amount", 0) > 0
        ]
        absorbs = [
            h
            for h in window_healing
            if h.get("type") == "absorbed" and h.get("amount", 0) > 0
        ]

        # Damage hits (red), heals (blue), and defensive/external buff apply/remove events
        # (green) merged into one chronological, left-to-right timeline ending at death —
        # shows not just what hit them, but whether/when they got healed or popped a cooldown.
        buff_events = _buff_events_in_window(buffs, target_id, window_start, death_ts)
        timeline = (
            [
                {
                    "kind": "damage",
                    "label": _ability_name(hit),
                    "ability_id": hit.get("abilityGameID"),
                    "icon": hit.get("ability_icon"),
                    "amount": hit.get("amount", 0),
                    "timestamp_ms": hit["timestamp"],
                    "seconds_before_death": round(
                        (death_ts - hit["timestamp"]) / 1000, 1
                    ),
                    # Only present on events WCL happened to sample the target's resources
                    # for (roughly once/sec/actor), so most hits won't carry this.
                    "hp_pct": round(100 * hit["hitPoints"] / hit["maxHitPoints"])
                    if hit.get("maxHitPoints")
                    else None,
                }
                for hit in hits
            ]
            + [
                {
                    "kind": "heal",
                    "label": _ability_name(heal),
                    "ability_id": heal.get("abilityGameID"),
                    "icon": heal.get("ability_icon"),
                    "amount": heal.get("amount", 0),
                    "timestamp_ms": heal["timestamp"],
                    "seconds_before_death": round(
                        (death_ts - heal["timestamp"]) / 1000, 1
                    ),
                    "hp_pct": round(100 * heal["hitPoints"] / heal["maxHitPoints"])
                    if heal.get("maxHitPoints")
                    else None,
                }
                for heal in heals
            ]
            + [
                {
                    "kind": "absorb",
                    "label": _ability_name(absorb),
                    "ability_id": absorb.get("abilityGameID"),
                    "icon": absorb.get("ability_icon"),
                    "amount": absorb.get("amount", 0),
                    "timestamp_ms": absorb["timestamp"],
                    "seconds_before_death": round(
                        (death_ts - absorb["timestamp"]) / 1000, 1
                    ),
                    "hp_pct": round(100 * absorb["hitPoints"] / absorb["maxHitPoints"])
                    if absorb.get("maxHitPoints")
                    else None,
                }
                for absorb in absorbs
            ]
            + [
                {
                    "kind": "buff_applied"
                    if b["type"] == "applybuff"
                    else "buff_removed",
                    "label": _ability_name(b),
                    "ability_id": b.get("abilityGameID"),
                    "icon": b.get("ability_icon"),
                    "amount": None,
                    "timestamp_ms": b["timestamp"],
                    "seconds_before_death": round(
                        (death_ts - b["timestamp"]) / 1000, 1
                    ),
                }
                for b in buff_events
            ]
        )
        # Sorted by the raw timestamp, not the rounded seconds_before_death display value --
        # events within the same 100ms round to identical displayed times (e.g. a heal at
        # 104184ms and the killing blow at 104186ms both round to "0.0s"), and sorting by the
        # rounded value ties them, falling back to insertion order rather than true sequence.
        timeline.sort(key=lambda e: e["timestamp_ms"])
        timeline = _group_consecutive_heals(timeline)

        # The killing blow is the latest hit matching the death's killing ability; matched
        # by ability rather than exact timestamp since WCL's death event can land a
        # millisecond or two after the actual killing damage event. Overkill is a field
        # WCL already includes on the raw damage event.
        matching_hits = [
            h for h in hits if _ability_name(h) == entry["killing_ability"]
        ]
        killing_hit = max(matching_hits, key=lambda h: h["timestamp"], default=None)

        entry.update(
            {
                "timeline": timeline,
                "killing_ability_overkill": killing_hit.get("overkill")
                if killing_hit
                else None,
                "cooldown_status": _cooldown_status(
                    class_cooldowns_by_class.get(actor.get("class") or "", []),
                    casts_by_source.get(target_id, []),
                    death_ts,
                    talent_gated_names,
                    player_talents.get(target_id, set()),
                    ability_icon_lookup,
                    consumables,
                    hp_samples_by_actor.get(target_id, ([], [])),
                ),
                "active_defensive_buffs": _active_buffs_at(
                    buff_intervals, target_id, death_ts, defensive_buff_names
                ),
            }
        )

        death_entries.append(entry)

    potion_kind_by_name = {
        c["name"]: c["kind"]
        for c in consumables
        if c["kind"] in ("healthstone", "healing_potion", "combat_potion")
    }
    raid_cooldown_usage = []
    potion_usage = []
    for cast in casts:
        source = actor_lookup.get(cast["sourceID"])
        if source is None:
            continue
        name = _ability_name(cast)
        cd = _lookup_cooldown(
            class_cooldowns_by_class.get(source.get("class") or "", []), name
        )
        if cd and cd["kind"] in ("raid", "healing"):
            raid_cooldown_usage.append(
                {
                    "player": source["name"],
                    "class": source.get("class"),
                    "ability": name,
                    "ability_id": cast.get("abilityGameID"),
                    "icon": cast.get("ability_icon"),
                    "timestamp_ms": cast["timestamp"],
                }
            )
        potion_kind = potion_kind_by_name.get(name)
        if potion_kind is not None:
            potion_usage.append(
                {
                    "player": source["name"],
                    "class": source.get("class"),
                    "kind": potion_kind,
                    "item": name,
                    "ability_id": cast.get("abilityGameID"),
                    "icon": cast.get("ability_icon"),
                    "timestamp_ms": cast["timestamp"],
                    "hp_pct_at_use": _nearest_hp_pct(
                        hp_samples_by_actor.get(cast["sourceID"], ([], [])),
                        cast["timestamp"],
                    )
                    if potion_kind in ("healthstone", "healing_potion")
                    else None,
                }
            )

    return {
        "deaths": death_entries,
        "raid_cooldown_usage": raid_cooldown_usage,
        "potion_usage": potion_usage,
    }


_HP_TRACKED_POTION_KINDS = ("healthstone", "healing_potion")


def character_ability_timeline(
    casts: list[dict[str, Any]],
    actor_id: int,
    actor_class: str | None,
    tracked_abilities: list[dict[str, Any]],
    hp_samples: tuple[list[int], list[int]] = ([], []),
    debuff_intervals: dict[tuple[int, int], list[tuple[int, int | None]]] | None = None,
    heal_absorb_flagged: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Every tracked ability (any kind) this actor cast during the whole fight, chronological.

    Computed live per request rather than stored on Fight.analysis, since it only depends on
    data already in FightRawEvents.casts plus the current TrackedAbility config: no need to
    reanalyze past pulls when a class cooldown/interrupt/dispel is added or edited.
    """
    debuff_intervals = debuff_intervals or {}
    heal_absorb_flagged = heal_absorb_flagged or []
    relevant = {
        a["name"]: a
        for a in tracked_abilities
        if a["wow_class"] is None or a["wow_class"] == actor_class
    }
    timeline = []
    for cast in casts:
        if cast["sourceID"] != actor_id or cast.get("fake"):
            continue
        info = relevant.get(_ability_name(cast))
        if info is None:
            continue
        is_hp_tracked_potion = info["kind"] in _HP_TRACKED_POTION_KINDS
        timeline.append(
            {
                "timestamp_ms": cast["timestamp"],
                "name": info["name"],
                "kind": info["kind"],
                "ability_id": cast.get("abilityGameID") or info.get("ability_id"),
                "icon": cast.get("ability_icon") or info.get("icon"),
                "hp_pct_at_use": _nearest_hp_pct(hp_samples, cast["timestamp"])
                if is_hp_tracked_potion
                else None,
                "active_debuffs": active_debuffs_at(
                    debuff_intervals,
                    actor_id,
                    cast["timestamp"],
                    heal_absorb_flagged,
                )
                if is_hp_tracked_potion
                else [],
            }
        )
    timeline.sort(key=lambda e: e["timestamp_ms"])
    return timeline


def death_usage_entries(
    actors: list[dict[str, Any]], deaths: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Every death in the fight as a pseudo-usage entry (name="Death", kind="death") in the same
    shape fight_ability_usage() produces, so the boss consistency view can plot/filter deaths
    alongside real ability uses with no separate UI path. icon/ability_id are left unset: the
    consistency view renders a fixed skull glyph for kind="death" rather than a per-death icon,
    since what killed a player varies pull to pull and a changing icon would be harder to spot
    at a glance than one consistent death marker.
    """
    actor_lookup = build_actor_lookup(actors)
    entries = []
    for death in deaths:
        actor = actor_lookup.get(death["targetID"])
        if actor is None:
            continue
        entries.append(
            {
                "player": actor["name"],
                "class": actor.get("class"),
                "name": "Death",
                "kind": "death",
                "ability_id": None,
                "icon": None,
                "timestamp_ms": death["timestamp"],
            }
        )
    return entries


def fight_ability_usage(
    actors: list[dict[str, Any]],
    casts: list[dict[str, Any]],
    tracked_abilities: list[dict[str, Any]],
    allowed_kinds: set[str],
    deaths: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Every tracked ability cast by every actor in the fight (not just one, unlike
    character_ability_timeline), restricted to `allowed_kinds`, plus a "Death" pseudo-entry per
    death (see death_usage_entries) when `deaths` is passed. Stored on FightAbilityUsage.usage --
    see shared/models.py: as the lean, page-ready source for the per-boss consistency view,
    which needs to page through every pull of a boss at once and can't afford to load full
    FightRawEvents.casts per request.
    """
    actor_lookup = build_actor_lookup(actors)
    by_class: dict[str | None, dict[str, dict[str, Any]]] = defaultdict(dict)
    for a in tracked_abilities:
        if a["kind"] in allowed_kinds:
            by_class[a["wow_class"]][a["name"]] = a

    usage = []
    for cast in casts:
        if cast.get("fake"):
            continue
        actor = actor_lookup.get(cast["sourceID"])
        if actor is None:
            continue
        name = _ability_name(cast)
        info = by_class[None].get(name) or by_class[actor.get("class")].get(name)
        if info is None:
            continue
        # "external" (a defensive cast on someone else) and "battle_res" are the tracked kinds
        # where who it was cast *on* matters as much as who cast it: every other kind is
        # self-cast or an undirected raid-wide cooldown, so target isn't captured for those to
        # keep entries lean.
        target = None
        target_class = None
        if info["kind"] in ("external", "battle_res"):
            target_actor = actor_lookup.get(cast.get("targetID"))
            if target_actor is not None:
                target = target_actor["name"]
                target_class = target_actor.get("class")
        usage.append(
            {
                "player": actor["name"],
                "class": actor.get("class"),
                "name": info["name"],
                "kind": info["kind"],
                "ability_id": cast.get("abilityGameID") or info.get("ability_id"),
                "icon": cast.get("ability_icon") or info.get("icon"),
                "timestamp_ms": cast["timestamp"],
                "target": target,
                "target_class": target_class,
            }
        )
    if deaths:
        usage.extend(death_usage_entries(actors, deaths))
    usage.sort(key=lambda e: e["timestamp_ms"])
    return usage


def avoidable_damage_hits(
    damage_taken: list[dict[str, Any]],
    debuffs: list[dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    avoidable_ids: set[int],
) -> list[dict[str, Any]]:
    """Every hit on an officer-flagged avoidable ability, whole fight, any target. Matched by
    ability_id, not name: see BossFlaggedAbility's docstring for why.

    Some avoidable abilities are a single instant hit (e.g. Heaven's Glaives, Dark Quasar) -- each
    DamageTaken event is its own mistake. Others are a standing-in-it ground effect that also
    applies a same-id debuff (e.g. Caustic Waves) and ticks repeatedly while the target remains
    inside: without collapsing those, one continuous stand-in-it would wrongly show as several
    separate violations, one per tick. So for any ability_id that has debuff apply/remove events
    of its own (via build_debuff_intervals_by_id), every DamageTaken event falling inside one
    continuous applydebuff-to-removedebuff span is merged into a single hit -- amount summed
    across the whole span, hp_pct_after from the span's last tick, timestamp from its first --
    and only leaving the effect and re-entering (a new apply after a remove) counts as a new
    violation. Abilities with no matching debuff data (the instant-hit case) keep the old
    one-event-one-hit behavior, since there's no span to collapse into.
    """
    if not avoidable_ids:
        return []
    intervals = build_debuff_intervals_by_id(debuffs)
    groups: dict[tuple, dict[str, Any]] = {}
    order: list[tuple] = []
    for index, event in enumerate(damage_taken):
        ability_id = event.get("abilityGameID")
        if ability_id not in avoidable_ids:
            continue
        target_id = event["targetID"]
        target = actor_lookup.get(target_id)
        if target is None:
            continue
        ts = event["timestamp"]
        span_start = next(
            (
                start
                for start, end in intervals.get((target_id, ability_id), [])
                if start <= ts and (end is None or ts <= end)
            ),
            None,
        )
        group_key = (
            (target_id, ability_id, span_start)
            if span_start is not None
            else (target_id, ability_id, "single", index)
        )
        hit_points = event.get("hitPoints")
        max_hit_points = event.get("maxHitPoints")
        hp_pct_after = (
            round(100 * hit_points / max_hit_points)
            if hit_points is not None and max_hit_points
            else None
        )
        if group_key not in groups:
            order.append(group_key)
            groups[group_key] = {
                "player": target["name"],
                "class": target.get("class"),
                "ability": _ability_name(event),
                "ability_id": ability_id,
                "icon": event.get("ability_icon"),
                "timestamp_ms": ts,
                "amount": 0,
                "hp_pct_after": hp_pct_after,
            }
        groups[group_key]["amount"] += event.get("amount", 0)
        groups[group_key]["hp_pct_after"] = hp_pct_after

    hits = [groups[key] for key in order]
    hits.sort(key=lambda e: e["timestamp_ms"])
    return hits


def boss_ability_usage_entries(
    actors: list[dict[str, Any]],
    damage_taken: list[dict[str, Any]],
    debuffs: list[dict[str, Any]],
    flagged_abilities: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every officer-flagged `BossFlaggedAbility` hit/debuff-apply, in the same {player, class,
    name, kind, ability_id, icon, timestamp_ms, target, target_class} shape fight_ability_usage()
    produces, so the boss consistency view (/logs/bosses/...) can plot boss mechanics on the same
    timeline as player cooldown/consumable usage -- see FightAbilityUsage.usage.

    `player`/`class` are the raider the mechanic hit/was applied to, not the boss:
    BossFlaggedAbility has no meaningful "caster" side to show, and knowing *who* got hit is what
    lets an officer compare it against that raider's own cooldown timing. `name`/`icon`/
    `ability_id` are always taken from the flagged row itself (not the raw event), so they line
    up with the chip key rendered from the same BossFlaggedAbility rows in
    web/routers/logs.py:_boss_consistency_context, even if avoidable_damage_hits()'s own
    event-sourced name were ever to drift from it.

    "avoidable_damage" reuses avoidable_damage_hits() (same multi-tick-span collapsing).
    "heal_absorb" has no hit to anchor to, so each continuous applydebuff-to-removedebuff span
    (via build_debuff_intervals_by_id) becomes one marker at its start.
    """
    if not flagged_abilities:
        return []
    actor_lookup = build_actor_lookup(actors)
    by_id = {a["ability_id"]: a for a in flagged_abilities}

    avoidable_ids = {
        a["ability_id"] for a in flagged_abilities if a["kind"] == "avoidable_damage"
    }
    entries = []
    for hit in avoidable_damage_hits(
        damage_taken, debuffs, actor_lookup, avoidable_ids
    ):
        flagged = by_id.get(hit["ability_id"])
        if flagged is None:
            continue
        entries.append(
            {
                "player": hit["player"],
                "class": hit["class"],
                "name": flagged["name"],
                "kind": "avoidable_damage",
                "ability_id": flagged["ability_id"],
                "icon": flagged["icon"],
                "timestamp_ms": hit["timestamp_ms"],
                "target": None,
                "target_class": None,
            }
        )

    heal_absorb_ids = {
        a["ability_id"] for a in flagged_abilities if a["kind"] == "heal_absorb"
    }
    if heal_absorb_ids:
        intervals = build_debuff_intervals_by_id(debuffs)
        for (target_id, ability_id), spans in intervals.items():
            if ability_id not in heal_absorb_ids:
                continue
            flagged = by_id.get(ability_id)
            target = actor_lookup.get(target_id)
            if flagged is None or target is None:
                continue
            for start, _end in spans:
                entries.append(
                    {
                        "player": target["name"],
                        "class": target.get("class"),
                        "name": flagged["name"],
                        "kind": "heal_absorb",
                        "ability_id": flagged["ability_id"],
                        "icon": flagged["icon"],
                        "timestamp_ms": start,
                        "target": None,
                        "target_class": None,
                    }
                )

    entries.sort(key=lambda e: e["timestamp_ms"])
    return entries


def boss_cast_usage_entries(boss_casts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every boss/add ability cast (see FightRawEvents.boss_casts: hostilityType="Enemies" WCL
    Casts events, unfiltered by ability or actor -- every NPC in the fight, not just the
    officer-curated BossFlaggedAbility subset) in the same {player, class, name, kind,
    ability_id, icon, timestamp_ms, target, target_class} shape fight_ability_usage() produces,
    so the boss consistency view can plot every distinct boss ability as a "boss timer"
    alongside player cooldown/consumable usage -- see FightAbilityUsage.usage.

    Only `type == "cast"` events count (not the preceding "begincast"), same reasoning as
    FightRawEvents.corrosive_spit_casts. "player" holds the casting NPC's own name (e.g. "The
    Twin Fangs", or an add's name) rather than a raider, since there's no raider side to a boss
    cast; kind="boss_cast" lets the client render/style it distinctly from a player-cast marker
    (see boss_consistency.html's isBoss check).
    """
    entries = [
        {
            "player": cast.get("source_name") or "Boss",
            "class": None,
            "name": cast["ability_name"],
            "kind": "boss_cast",
            "ability_id": cast.get("abilityGameID"),
            "icon": cast.get("ability_icon"),
            "timestamp_ms": cast["timestamp"],
            "target": None,
            "target_class": None,
        }
        for cast in boss_casts
        if cast.get("type") == "cast" and cast.get("ability_name")
    ]
    entries.sort(key=lambda e: e["timestamp_ms"])
    return entries


# Midnight Falls-specific: getting hit by any of these while holding a Dawn Crystal (marked by
# the self-applied "Glimmering" debuff) spawns a soak orb on the floor: a mistake regardless of
# BossFlaggedAbility config, so this is hardcoded rather than officer-configurable.
DAWN_CRYSTAL_DANGEROUS_ABILITIES = {
    "Heaven's Glaives",
    "Dark Quasar",
    "Starsplinter",
    "Criticality",
}
# Heaven's Glaives (and possibly the others) sweeps across a target several times as it moves,
# logging one damage event per tick a few hundred ms apart: confirmed against real pulls
# (gaps under ~300ms within a burst, next burst always 2s+ later). Consecutive same-player/
# same-ability hits closer together than this are one mistake, not several.
DAWN_CRYSTAL_CLUSTER_WINDOW_MS = 2000


def dawn_crystal_violations(
    damage_taken: list[dict[str, Any]],
    dawn_crystal_debuffs: list[dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every hit on a DAWN_CRYSTAL_DANGEROUS_ABILITIES ability while the target was holding a
    Dawn Crystal. Empty for every boss but Midnight Falls, since dawn_crystal_debuffs is only
    ever populated there. Shown on the Summary tab as "<player> hit by <ability> while holding
    crystal": damage amount/hp% aren't relevant to that framing, so unlike
    avoidable_damage_hits() this doesn't carry them.

    Consecutive same-player/same-ability hits within DAWN_CRYSTAL_CLUSTER_WINDOW_MS are merged
    into one entry (first hit's timestamp): otherwise a single multi-tick Glaives sweep would
    count as several violations. Deliberately not applied to avoidable_damage_hits() itself: that
    function is shared by every boss's BossFlaggedAbility config, and not every avoidable ability
    elsewhere is a multi-tick sweep like this one.
    """
    if not dawn_crystal_debuffs:
        return []
    intervals = build_debuff_intervals(dawn_crystal_debuffs)
    raw_hits = []
    for event in damage_taken:
        name = _ability_name(event)
        if name not in DAWN_CRYSTAL_DANGEROUS_ABILITIES:
            continue
        target_id = event["targetID"]
        spans = intervals.get((target_id, "Glimmering"), [])
        ts = event["timestamp"]
        if not any(start <= ts and (end is None or ts <= end) for start, end in spans):
            continue
        target = actor_lookup.get(target_id)
        if target is None:
            continue
        raw_hits.append(
            {
                "player": target["name"],
                "class": target.get("class"),
                "ability": name,
                "ability_id": event.get("abilityGameID"),
                "icon": event.get("ability_icon"),
                "timestamp_ms": ts,
            }
        )
    raw_hits.sort(key=lambda e: (e["player"], e["ability"], e["timestamp_ms"]))

    hits = []
    cluster = None
    last_ts = None
    for hit in raw_hits:
        if (
            cluster is not None
            and cluster["player"] == hit["player"]
            and cluster["ability"] == hit["ability"]
            and hit["timestamp_ms"] - last_ts <= DAWN_CRYSTAL_CLUSTER_WINDOW_MS
        ):
            pass
        else:
            if cluster is not None:
                hits.append(cluster)
            cluster = dict(hit)
        last_ts = hit["timestamp_ms"]
    if cluster is not None:
        hits.append(cluster)

    hits.sort(key=lambda e: e["timestamp_ms"])
    return hits


# Ula'tek-specific: getting hit by Caustic Waves while marked with the boss-applied "Malignant
# Shell" debuff (carrying an egg) spawns an add: a mistake regardless of BossFlaggedAbility
# config, so this is hardcoded rather than officer-configurable, same reasoning as Midnight
# Falls' Dawn Crystal (dawn_crystal_violations). Unlike that mechanic, both Malignant Shell and
# Caustic Waves are boss-sourced, so they're already present in FightRawEvents.debuffs/
# damage_taken -- no separate ingestion column needed.
#
# Mythic uses a differently named egg debuff, "Noxious Shell" (id 1307612), in place of Heroic/
# Normal's "Malignant Shell" (id 1295360): confirmed 2026-11-05 against prod pulls that it behaves
# the same (paired apply/remove, same-named ~1s self-damage ticks while held, removed at the
# Spectral Coils deposit) and that a pull only ever carries one of the two. Mythic's mass waves
# are smaller (8 eggs vs Heroic's 11-16), still above ULATEK_EGG_INTERMISSION_MIN_HOLDERS.
ULATEK_EGG_DEBUFF_NAMES = frozenset({"Malignant Shell", "Noxious Shell"})
ULATEK_EGG_DANGEROUS_ABILITY = "Caustic Waves"
# Caustic Waves ticks roughly once a second while a target stands in it: confirmed against real
# pulls. Consecutive same-player hits closer together than this are one continuous exposure, not
# several separate mistakes -- same reasoning as DAWN_CRYSTAL_CLUSTER_WINDOW_MS.
ULATEK_EGG_CLUSTER_WINDOW_MS = 2000
# The hit that triggers the violation is also what pops the egg: confirmed against a real kill
# pull, WCL logs Malignant Shell's removedebuff within ~25ms of (sometimes a few ms *before*) the
# Caustic Waves damage event that caused it, rather than strictly after it. A hit landing this
# soon after the debuff's interval end still counts as "while holding the egg" rather than being
# excluded by a strict end-of-interval check. Kept tight (comfortably above the observed ~25ms,
# far below the ~1s gap to the next Caustic Waves tick) so it can't accidentally swallow a real
# post-removal hit.
ULATEK_EGG_REMOVAL_GRACE_MS = 50
# Malignant Shell has no expiration of its own -- it only ever falls off via the trigger event
# itself (a Caustic Waves hit or a death) -- but WCL doesn't reliably log that removedebuff before
# a wipe ends the pull, leaving the interval wrongly open through the rest of it: confirmed
# against a real wipe where two players' last Malignant Shell self-damage tick (same name,
# ~1s cadence, dealt while it's actively held) landed 27s and 230s before their later, unrelated
# death, which an open-interval-trusts-forever check wrongly flagged as egg violations. So an
# *open* interval (no removedebuff logged at all) additionally requires a tick within this long
# before the trigger to corroborate the hold; a *closed* interval (removedebuff logged, see
# ULATEK_EGG_REMOVAL_GRACE_MS) is trusted on its own -- confirmed real against all four true
# violations found (two hits, two deaths), which all had a removedebuff logged within
# ULATEK_EGG_REMOVAL_GRACE_MS of the trigger. Comfortably above the observed real-trigger gaps
# to their last tick (~300-900ms), comfortably below a deposit-then-later-trigger gap.
ULATEK_EGG_TICK_CORROBORATION_WINDOW_MS = 1500


def _egg_spans(
    intervals: dict[tuple[int, str], list[tuple[int, int | None]]], target_id: int
) -> list[tuple[int, int | None]]:
    """This actor's egg-carry intervals under whichever ULATEK_EGG_DEBUFF_NAMES name the pull
    uses (see build_debuff_intervals for the span shape)."""
    return [
        span
        for name in ULATEK_EGG_DEBUFF_NAMES
        for span in intervals.get((target_id, name), [])
    ]


def ulatek_egg_violations(
    damage_taken: list[dict[str, Any]],
    debuffs: list[dict[str, Any]],
    deaths: list[dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every hit on Caustic Waves, or death, while the target was marked with Malignant Shell
    (holding an egg) -- either spawns an add. Empty for every boss but Ula'tek, since none of
    these signals exist elsewhere. Shown on the Summary tab as "<player> hit by Caustic Waves
    while holding an egg" or "<player> died while holding an egg" (`died=True`): mirrors
    dawn_crystal_violations()'s framing and clustering, but reads directly from the fight's
    already-ingested debuffs/damage_taken/deaths rather than a boss-specific ingestion column.

    A trigger up to ULATEK_EGG_REMOVAL_GRACE_MS after the debuff's logged removal still counts:
    see that constant's own comment for why the removedebuff event can be logged at or just
    before the triggering hit/death rather than strictly after it. Confirmed against a real kill
    pull for both triggers (a Caustic Waves hit and, separately, a death to an unrelated melee
    swing while still marked).

    An interval left open (no removedebuff logged at all, see ULATEK_EGG_TICK_CORROBORATION_WINDOW_MS)
    additionally requires a nearby Malignant Shell self-damage tick to corroborate the hold,
    rather than trusting the open interval alone: see that constant's own comment for the false
    positives that produced on a real wipe.
    """
    if not debuffs:
        return []
    intervals = build_debuff_intervals(debuffs)
    tick_times_by_target: dict[int, list[int]] = defaultdict(list)
    for event in damage_taken:
        if _ability_name(event) in ULATEK_EGG_DEBUFF_NAMES:
            tick_times_by_target[event["targetID"]].append(event["timestamp"])

    def _held_egg_at(target_id: int, ts: int) -> bool:
        for start, end in _egg_spans(intervals, target_id):
            if start > ts:
                continue
            if end is not None:
                if ts <= end + ULATEK_EGG_REMOVAL_GRACE_MS:
                    return True
                continue
            prior_ticks = [
                t for t in tick_times_by_target.get(target_id, []) if t <= ts
            ]
            if (
                prior_ticks
                and ts - max(prior_ticks) <= ULATEK_EGG_TICK_CORROBORATION_WINDOW_MS
            ):
                return True
        return False

    raw_hits = []
    for event in damage_taken:
        name = _ability_name(event)
        if name != ULATEK_EGG_DANGEROUS_ABILITY:
            continue
        target_id = event["targetID"]
        ts = event["timestamp"]
        if not _held_egg_at(target_id, ts):
            continue
        target = actor_lookup.get(target_id)
        if target is None:
            continue
        raw_hits.append(
            {
                "player": target["name"],
                "class": target.get("class"),
                "ability": name,
                "ability_id": event.get("abilityGameID"),
                "icon": event.get("ability_icon"),
                "timestamp_ms": ts,
                "died": False,
            }
        )
    for death in deaths:
        target_id = death["targetID"]
        ts = death["timestamp"]
        if not _held_egg_at(target_id, ts):
            continue
        target = actor_lookup.get(target_id)
        if target is None:
            continue
        raw_hits.append(
            {
                "player": target["name"],
                "class": target.get("class"),
                "ability": death.get("killing_ability_name") or "Unknown Ability",
                "ability_id": death.get("killingAbilityGameID"),
                "icon": death.get("killing_ability_icon"),
                "timestamp_ms": ts,
                "died": True,
            }
        )
    raw_hits.sort(key=lambda e: (e["player"], e["ability"], e["timestamp_ms"]))

    hits = []
    cluster = None
    last_ts = None
    for hit in raw_hits:
        if (
            cluster is not None
            and cluster["player"] == hit["player"]
            and cluster["ability"] == hit["ability"]
            and cluster["died"] == hit["died"]
            and hit["timestamp_ms"] - last_ts <= ULATEK_EGG_CLUSTER_WINDOW_MS
        ):
            pass
        else:
            if cluster is not None:
                hits.append(cluster)
            cluster = dict(hit)
        last_ts = hit["timestamp_ms"]
    if cluster is not None:
        hits.append(cluster)

    hits.sort(key=lambda e: e["timestamp_ms"])
    return hits


def ulatek_caustic_waves_hits(
    damage_taken: list[dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    roster: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Per-raider count of every Caustic Waves hit on Ula'tek, egg-carrier or not -- the
    "how many wave hits in total" read that sits alongside ulatek_egg_violations() (which
    flags only the subset taken while holding an egg). Consecutive same-target hits within
    ULATEK_EGG_CLUSTER_WINDOW_MS are one continuous stand-in, counted once rather than once
    per ~1s tick, matching that function's clustering.

    Returns [] when nobody was hit at all; otherwise one row per roster member, players
    never hit included at count 0 (rendered green, "confirmed clean this pull", same as the
    Twin Fangs fail grids), sorted most hits first then by player name. Empty for every
    boss but Ula'tek. Shown on the Mechanics tab.
    """
    hits_by_target: dict[int, int] = defaultdict(int)
    last_ts: dict[int, int] = {}
    for event in sorted(
        (e for e in damage_taken if _ability_name(e) == ULATEK_EGG_DANGEROUS_ABILITY),
        key=lambda e: (e["targetID"], e["timestamp"]),
    ):
        target_id = event["targetID"]
        ts = event["timestamp"]
        prev_ts = last_ts.get(target_id)
        last_ts[target_id] = ts
        if prev_ts is not None and ts - prev_ts <= ULATEK_EGG_CLUSTER_WINDOW_MS:
            continue
        hits_by_target[target_id] += 1

    counts: dict[str, int] = defaultdict(int)
    for target_id, n in hits_by_target.items():
        target = actor_lookup.get(target_id)
        if target is None:
            continue
        counts[target["name"]] += n

    if not counts:
        return []
    return sorted(
        (
            {
                "player": r["name"],
                "class": r["class"],
                "count": counts.get(r["name"], 0),
            }
            for r in roster
        ),
        key=lambda e: (-e["count"], e["player"]),
    )


# Ula'tek-specific: eggs are an everyone-helps mechanic, not an assignment -- players pick up
# the boss-applied "Malignant Shell" debuff (the same one ulatek_egg_violations keys on), carry
# it, and deposit it (a plain removedebuff). This surfaces how much each raider did, split into
# two contexts:
#   * intermission -- the one mass pickup wave (a run of applies covering at least
#     ULATEK_EGG_INTERMISSION_MIN_HOLDERS distinct roster players) whose carriers' pickup
#     positions fall into two cleanly separated blobs (see _split_two_sides): that separation
#     *is* the two teams physically splitting, which is what makes it the intermission.
#     Confirmed against reports 8m6CLWbFZqkR4VfX and WC9ncPAHavyfGq3Q: pulls that get there have
#     ~3 mass waves (~75s / ~210s / ~330s) but typically only the middle one blob-splits.
#   * outside the intermission -- every other Malignant Shell pickup: the targeted one-or-two-
#     player use, and any mass wave that never resolved into a team split. Counted per raider.
# A carry cycle is one applydebuff and its matching removedebuff (build_debuff_intervals): a
# closed interval is a completed pickup+deposit, an open one was still held at a death or the
# pull's end. "Carried multiple" just means more than one pickup in the same context.
#
# Team is read from each carrier's position at the moment they picked their egg up (the nearest
# DamageTaken resource sample to their Malignant Shell applydebuff -- DamageTaken is ingested
# with includeResources, see bot/wcl_positions.py), which clusters far tighter than a
# whole-window average (players scatter to their deposit points straight afterwards).
# Non-carriers are placed from their position around the wave's median pickup time. The two
# blobs are named Team 1 / Team 2 to match the raid-wide assignment (see ulatek_team_assignment,
# anchored on Grasping Fangs tether-break order); with no assignment available the
# lower-coordinate blob is just called Team 1. The "(blue)" / "(orange)" in the label is the
# raid's own name for each team, not a styling hint.
ULATEK_EGG_INTERMISSION_MIN_HOLDERS = 6
# A fresh run of Malignant Shell applies this long after the previous one starts a new wave:
# intra-wave spread is ~5s, real waves are ~130s apart.
ULATEK_EGG_OCCURRENCE_GAP_MS = 20_000
# How far from a pickup a DamageTaken position sample can be and still stand in for where the
# player was at that pickup (WCL samples resources roughly once a second per actor).
ULATEK_EGG_PICKUP_POSITION_WINDOW_MS = 4_000
# The larger axis gap, as a fraction of that axis's full spread, has to reach this for the two
# groups to count as distinct physical teams. Real splits measured 0.70-0.88 across the pulls
# above; a single milling group measured 0.15-0.47.
ULATEK_EGG_SIDE_MIN_SEPARATION = 0.55
# ...and neither team may be smaller than this fraction of the placed players. A real split is
# 40-47% / 53-60%; a lopsided "split" of one group is just an outlier or two.
ULATEK_EGG_SIDE_MIN_SHARE = 0.30


def _split_two_sides(
    positions: dict[str, tuple[float, float]],
) -> tuple[dict[str, int], bool]:
    """Split named 2D points into two groups along whichever of x/y separates them best, or one
    group (every name -> 0, False) when they aren't cleanly separated -- see
    ULATEK_EGG_SIDE_MIN_SEPARATION / ULATEK_EGG_SIDE_MIN_SHARE. Group 0 is always the
    lower-coordinate side on the chosen axis, so the label is stable from one occurrence to the
    next within a pull.
    """
    names = list(positions)
    if len(names) < 4:
        return {n: 0 for n in names}, False
    best: tuple[float, int, float] | None = None
    for axis in (0, 1):
        vals = sorted(positions[n][axis] for n in names)
        spread = vals[-1] - vals[0]
        if spread <= 0:
            continue
        gap, lo, hi = max(
            (vals[i + 1] - vals[i], vals[i], vals[i + 1]) for i in range(len(vals) - 1)
        )
        low_count = sum(1 for n in names if positions[n][axis] <= lo)
        share = min(low_count, len(names) - low_count) / len(names)
        ratio = gap / spread
        if share >= ULATEK_EGG_SIDE_MIN_SHARE and (best is None or ratio > best[0]):
            best = (ratio, axis, (lo + hi) / 2)
    if best is None or best[0] < ULATEK_EGG_SIDE_MIN_SEPARATION:
        return {n: 0 for n in names}, False
    _, axis, threshold = best
    return {n: (0 if positions[n][axis] < threshold else 1) for n in names}, True


def _egg_apply_clusters(debuffs: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Malignant Shell applydebuff events grouped into waves (a gap over
    ULATEK_EGG_OCCURRENCE_GAP_MS starts a new one), each wave time-sorted."""
    applies = sorted(
        (
            e
            for e in debuffs
            if _ability_name(e) in ULATEK_EGG_DEBUFF_NAMES
            and e.get("type") == "applydebuff"
        ),
        key=lambda e: e["timestamp"],
    )
    waves: list[list[dict[str, Any]]] = []
    for event in applies:
        if (
            waves
            and event["timestamp"] - waves[-1][-1]["timestamp"]
            <= ULATEK_EGG_OCCURRENCE_GAP_MS
        ):
            waves[-1].append(event)
        else:
            waves.append([event])
    return waves


def _egg_wave_holders(
    wave: list[dict[str, Any]], name_by_id: dict[int, str], roster_names: set[str]
) -> set[str]:
    """Distinct roster players who got a Malignant Shell apply in this wave."""
    return {
        name for e in wave if (name := name_by_id.get(e["targetID"])) in roster_names
    }


def _nearest_position_sample(
    samples: list[tuple[int, float, float]] | None, ts: int
) -> tuple[float, float] | None:
    """The (x, y) of the sample closest to `ts`, or None if the nearest is more than
    ULATEK_EGG_PICKUP_POSITION_WINDOW_MS away. `samples` is a time-sorted (ts, x, y) list."""
    if not samples:
        return None
    idx = bisect_left(samples, (ts,))
    best_i = None
    for i in (idx - 1, idx):
        if not 0 <= i < len(samples):
            continue
        if abs(samples[i][0] - ts) > ULATEK_EGG_PICKUP_POSITION_WINDOW_MS:
            continue
        if best_i is None or abs(samples[i][0] - ts) < abs(samples[best_i][0] - ts):
            best_i = i
    return (samples[best_i][1], samples[best_i][2]) if best_i is not None else None


def _position_samples_by_id(
    damage_taken: list[dict[str, Any]],
) -> dict[int, list[tuple[int, float, float]]]:
    """targetID -> time-sorted (ts, x, y), from DamageTaken events that carried a resource
    sample (ingested with includeResources, see bot/wcl_positions.py)."""
    by_id: dict[int, list[tuple[int, float, float]]] = defaultdict(list)
    for event in damage_taken:
        if "x" in event and event.get("targetID") is not None:
            by_id[event["targetID"]].append(
                (event["timestamp"], event["x"], event["y"])
            )
    for samples in by_id.values():
        samples.sort()
    return by_id


def _egg_wave_blob_assignment(
    wave: list[dict[str, Any]],
    samples_by_id: dict[int, list[tuple[int, float, float]]],
    deaths_by_player: dict[str, dict[str, Any]],
    roster: list[dict[str, Any]],
    name_by_id: dict[int, str],
    id_by_name: dict[str, int],
) -> tuple[dict[str, int], bool]:
    """Split a Malignant Shell wave's players into two position blobs (name -> 0/1, 0 the
    lower-coordinate side) via _split_two_sides. Carriers are placed at their own pickup, living
    non-carriers at the wave's median pickup time. Returns ({}, False) when the blobs don't
    cleanly separate. Shared by _egg_pickup_entry and _intermission_teams."""
    roster_names = {r["name"] for r in roster}
    start_ts = wave[0]["timestamp"]
    ordered_ts = sorted(e["timestamp"] for e in wave)
    median_ts = ordered_ts[len(ordered_ts) // 2]
    first_pickup: dict[str, int] = {}
    for event in wave:
        name = name_by_id.get(event["targetID"])
        if name in roster_names and name not in first_pickup:
            first_pickup[name] = event["timestamp"]

    def _alive_at_start(name: str) -> bool:
        death = deaths_by_player.get(name)
        return not (death and death["timestamp_ms"] <= start_ts)

    placed: dict[str, tuple[float, float]] = {}
    for name, ts in first_pickup.items():
        pos = _nearest_position_sample(samples_by_id.get(id_by_name.get(name, -1)), ts)
        if pos is not None:
            placed[name] = pos
    for r in roster:
        name = r["name"]
        if name not in first_pickup and _alive_at_start(name):
            pos = _nearest_position_sample(
                samples_by_id.get(id_by_name.get(name, -1)), median_ts
            )
            if pos is not None:
                placed[name] = pos
    return _split_two_sides(placed)


def _egg_deposit_count(
    intervals: dict[tuple[int, str], list[tuple[int, int | None]]],
    target_id: int,
    window: tuple[int, int],
) -> int:
    """How many Malignant Shell carry cycles this actor closed (applied then removed, a
    deposit) with the apply inside `window`. An open interval was still held at a death or the
    pull's end, so it doesn't count."""
    lo, hi = window
    return sum(
        1
        for start, end in _egg_spans(intervals, target_id)
        if lo <= start <= hi and end is not None
    )


def _egg_team_label(team_number: int) -> str:
    """ "Team 1 (blue)" / "Team 2 (orange)" -- see ulatek_team_label."""
    return ulatek_team_label(f"Team {team_number}")


def _egg_team_numbers(
    blob_members: list[list[str]], team_by_player: dict[str, str] | None
) -> list[int]:
    """Team number (1 or 2) for each position blob. Uses `team_by_player` (the raid-wide
    assignment, see ulatek_team_assignment) when the two blobs map to distinct teams by member
    majority; otherwise falls back to blob order (blob 0 -> Team 1), which _split_two_sides
    already makes the lower-coordinate side."""
    if team_by_player and len(blob_members) == 2:
        majorities = [
            Counter(
                team_by_player[n] for n in members if n in team_by_player
            ).most_common(1)
            for members in blob_members
        ]
        picked = [m[0][0] if m else None for m in majorities]
        if picked[0] and picked[1] and picked[0] != picked[1]:
            return [1 if p == "Team 1" else 2 for p in picked]
    return list(range(1, len(blob_members) + 1))


def _egg_pickup_entry(
    wave: list[dict[str, Any]],
    occ_number: int,
    samples_by_id: dict[int, list[tuple[int, float, float]]],
    intervals: dict[tuple[int, str], list[tuple[int, int | None]]],
    deaths_by_player: dict[str, dict[str, Any]],
    roster: list[dict[str, Any]],
    name_by_id: dict[int, str],
    id_by_name: dict[str, int],
    class_by_name: dict[str, str | None],
    team_by_player: dict[str, str] | None,
) -> dict[str, Any] | None:
    """One ulatek_egg_pickups() entry for a single intermission wave, or None when the wave's
    pickup positions don't cleanly separate into two teams (see _split_two_sides) -- only the
    real team split is the intermission; every other Malignant Shell wave is counted by
    ulatek_egg_outside_pickups(). Carries each carrier's pickup/deposit counts and who on each
    team helped with none."""
    roster_names = {r["name"] for r in roster}
    pickup_ts: dict[str, list[int]] = defaultdict(list)
    for event in wave:
        name = name_by_id.get(event["targetID"])
        if name in roster_names:
            pickup_ts[name].append(event["timestamp"])

    start_ts = wave[0]["timestamp"]
    end_ts = wave[-1]["timestamp"]
    carry_window = (start_ts - 2_000, end_ts + ULATEK_EGG_OCCURRENCE_GAP_MS)

    def _alive_at(name: str, ts: int) -> bool:
        death = deaths_by_player.get(name)
        return not (death and death["timestamp_ms"] <= ts)

    non_carriers = [
        r["name"]
        for r in roster
        if r["name"] not in pickup_ts and _alive_at(r["name"], start_ts)
    ]

    def _carrier(name: str) -> dict[str, Any]:
        return {
            "player": name,
            "class": class_by_name.get(name),
            "pickups": len(pickup_ts[name]),
            "deposits": _egg_deposit_count(
                intervals, id_by_name.get(name, -1), carry_window
            ),
        }

    assignment, sides_known = _egg_wave_blob_assignment(
        wave, samples_by_id, deaths_by_player, roster, name_by_id, id_by_name
    )
    if not sides_known:
        return None
    placed = set(assignment)
    blob_members = [
        [n for n, grp in assignment.items() if grp == 0],
        [n for n, grp in assignment.items() if grp == 1],
    ]
    team_numbers = _egg_team_numbers(blob_members, team_by_player)
    teams = []
    for blob_idx, members in enumerate(blob_members):
        teams.append(
            {
                "label": _egg_team_label(team_numbers[blob_idx]),
                "team": team_numbers[blob_idx],
                "carriers": sorted(
                    (_carrier(n) for n in members if n in pickup_ts),
                    key=lambda c: (-c["pickups"], c["player"]),
                ),
                "no_pickup": sorted(
                    (
                        {"player": n, "class": class_by_name.get(n)}
                        for n in members
                        if n not in pickup_ts
                    ),
                    key=lambda m: m["player"],
                ),
            }
        )
    teams.sort(key=lambda t: t["team"])

    unplaced = sorted(
        (
            {
                "player": n,
                "class": class_by_name.get(n),
                "picked_up": n in pickup_ts,
                "pickups": len(pickup_ts.get(n, ())),
            }
            for n in set(pickup_ts) | set(non_carriers)
            if n not in placed
        ),
        key=lambda p: p["player"],
    )
    dead = sorted(
        (
            {"player": r["name"], "class": r.get("class")}
            for r in roster
            if r["name"] not in pickup_ts and not _alive_at(r["name"], start_ts)
        ),
        key=lambda d: d["player"],
    )
    return {
        "occurrence": occ_number,
        "start_timestamp_ms": start_ts,
        "end_timestamp_ms": end_ts,
        "teams": teams,
        "unplaced": unplaced,
        "dead": dead,
        "helped": len(pickup_ts),
        "expected": sum(1 for r in roster if _alive_at(r["name"], start_ts)),
    }


def ulatek_egg_pickups(
    debuffs: list[dict[str, Any]],
    damage_taken: list[dict[str, Any]],
    deaths_by_player: dict[str, dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    roster: list[dict[str, Any]],
    team_by_player: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """One entry per Ula'tek intermission: how much each raider helped with eggs, split into the
    two teams. Empty for every boss but Ula'tek (no Malignant Shell) and for pulls that never
    reached an intermission.

    The intermission is the Malignant Shell wave (a run of applydebuffs covering at least
    ULATEK_EGG_INTERMISSION_MIN_HOLDERS distinct roster players, see ULATEK_EGG_OCCURRENCE_GAP_MS)
    whose carriers' positions at pickup cleanly separate into two blobs (see _split_two_sides) --
    that separation IS the two teams physically splitting. Every other Malignant Shell wave (and
    the debuff's targeted use) is counted by ulatek_egg_outside_pickups() instead.

    `team_by_player` (see ulatek_team_assignment) names each blob Team 1 / Team 2 by member
    majority so the labels line up with Grasping Fangs and Spectral Coils; without it the
    lower-coordinate blob is just called Team 1.

    Each entry is {occurrence, start_timestamp_ms, end_timestamp_ms, teams, unplaced, dead,
    helped, expected}. `teams` is the two {label, team, carriers, no_pickup} ordered Team 1 then
    Team 2: `label` is "Team 1 (blue)" / "Team 2 (orange)" (the colour is the raid's name, not
    styling), `carriers` is [{player, class, pickups, deposits}] most-pickups-first (pickups > 1
    means they carried more than one; deposits < pickups means one was still held at a death or
    the pull's end), `no_pickup` the placed team members who grabbed none. `unplaced` is roster
    players with no usable position sample ({player, class, picked_up, pickups}); `dead` is
    roster dead before the wave started. `helped` is distinct carriers, `expected` the living
    roster at wave start (there are more players than eggs, so helped < expected is normal and
    not a fail).
    """
    waves = _egg_apply_clusters(debuffs)
    if not waves:
        return []

    samples_by_id = _position_samples_by_id(damage_taken)
    name_by_id = {aid: a["name"] for aid, a in actor_lookup.items()}
    id_by_name = {a["name"]: aid for aid, a in actor_lookup.items()}
    class_by_name = {a["name"]: a.get("class") for a in actor_lookup.values()}
    roster_names = {r["name"] for r in roster}
    intervals = build_debuff_intervals(debuffs)

    entries = []
    for wave in waves:
        if (
            len(_egg_wave_holders(wave, name_by_id, roster_names))
            < ULATEK_EGG_INTERMISSION_MIN_HOLDERS
        ):
            continue
        entry = _egg_pickup_entry(
            wave,
            len(entries) + 1,
            samples_by_id,
            intervals,
            deaths_by_player,
            roster,
            name_by_id,
            id_by_name,
            class_by_name,
            team_by_player,
        )
        if entry is not None:
            entries.append(entry)
    return entries


def ulatek_egg_outside_pickups(
    debuffs: list[dict[str, Any]],
    intermissions: list[dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    roster: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Per-raider Malignant Shell pickups that were NOT part of the intermission -- the debuff's
    targeted use and any mass wave that didn't resolve into a team split. `intermissions` is the
    ulatek_egg_pickups() output; a pickup whose apply falls inside one of its
    [start_timestamp_ms, end_timestamp_ms] windows is excluded.

    Roster-complete and most-pickups-first: every raider gets an entry so a zero shows too.
    Empty only when the boss isn't Ula'tek (no Malignant Shell at all). Each entry is
    {player, class, pickups, deposits}; `deposits` is completed carry cycles (applied then
    removed), so pickups minus deposits is eggs still held at a death or the pull's end.
    """
    if not any(_ability_name(e) in ULATEK_EGG_DEBUFF_NAMES for e in debuffs):
        return []
    name_by_id = {aid: a["name"] for aid, a in actor_lookup.items()}
    intermission_windows = [
        (occ["start_timestamp_ms"], occ["end_timestamp_ms"]) for occ in intermissions
    ]
    counts: dict[str, dict[str, Any]] = {
        r["name"]: {
            "player": r["name"],
            "class": r.get("class"),
            "pickups": 0,
            "deposits": 0,
        }
        for r in roster
    }
    for (target_id, dname), spans in build_debuff_intervals(debuffs).items():
        name = name_by_id.get(target_id)
        if dname not in ULATEK_EGG_DEBUFF_NAMES or name not in counts:
            continue
        for start, end in spans:
            if any(lo <= start <= hi for lo, hi in intermission_windows):
                continue
            counts[name]["pickups"] += 1
            if end is not None:
                counts[name]["deposits"] += 1
    return sorted(counts.values(), key=lambda e: (-e["pickups"], e["player"]))


# Ula'tek-specific: the burn phases. Ula'tek casts Rage of the Shackled (id 1286860), which spawns
# a Venomous Heart add that takes increased damage; the Heart then casts Venomous Heart (id
# 1299526) once, from its own actor id, at the instant it becomes targetable. The raid is meant to
# switch single-target onto the Heart until it despawns. Confirmed against ~18 ingested pulls
# (report 1405 / pull 23 among them): the Heart despawns ~20s after its cast -- the last
# player cast landing on the Heart's actor id sat at +19.9s in every non-wipe pull, tightly
# clustered -- and each pull has one or two burns ~149s apart. The Heart's actor id varies per
# report but is read straight off the Venomous Heart cast's sourceID, so no name resolution is
# needed. Hardcoded rather than officer-configurable, same reasoning as Ula'tek egg.
ULATEK_RAGE_OF_THE_SHACKLED_CAST_ID = 1286860
ULATEK_VENOMOUS_HEART_CAST_ID = 1299526
# Padded above the observed ~19.9s max so a cast leaving as the Heart despawns isn't clipped;
# clamped to the next burn's anchor so the pad can't bleed into the long (~149s) gap between
# burns. On a wipe mid-burn the window still reads a nominal ~21s -- the casts simply stop where
# the raid died.
ULATEK_BURN_WINDOW_MS = 21_000


def ulatek_venomous_heart_casts(
    casts: list[dict[str, Any]],
    boss_casts: list[dict[str, Any]],
    deaths_by_player: dict[str, dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    roster: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """One entry per Ula'tek burn phase: how many spells each raider cast during the ~20s the
    Venomous Heart is up, split by what they were aimed at. The headline is `heart` -- casts on
    the Heart's own actor id, i.e. the single-target the raid is meant to be doing. `boss` is
    casts left on Ula'tek's body, `friendly` heals/externals on a raider, `other` any other
    enemy, `untargeted` everything with no actor target (ground-targeted AoE, self cooldowns and
    buffs alike -- WCL cast events carry no way to tell those apart, so they share one bucket and
    the per-cast `casts` list below is what an officer eyeballs for AoE-vs-buff).

    Only `type == "cast"` events count (a completed cast, not the preceding begincast or an
    empower's start/end), same convention as boss_cast_usage_entries. Casts from non-roster
    source ids (pets, guardians) are dropped. Empty for every boss but Ula'tek, and for an
    Ula'tek pull whose boss_casts predates that column (no Venomous Heart cast to anchor on).

    Each entry: {index (1-based), start_ms, end_ms, duration_ms, players}. `players` covers the
    full roster (a raider who cast nothing in the window is included at all-zero), sorted most
    heart casts first, then most total, then alive-before-dead, then by name. Each player row
    carries the bucket counts, `total`, `casts` (every counted cast: {name, ability_id, icon,
    bucket, timestamp_ms}), `dead_before` (died at or before this burn's start, so a zero row is
    "dead" not "stood there"; only set when they cast nothing, so a battle-rez that then casts
    still reads normally), and `died_at_ms` (absolute timestamp if they died mid-window, else
    None). Shown on the Mechanics tab.
    """
    heart_ids = {
        e.get("sourceID")
        for e in boss_casts
        if e.get("abilityGameID") == ULATEK_VENOMOUS_HEART_CAST_ID
        and e.get("type") == "cast"
    }
    if not heart_ids:
        return []
    boss_ids = {
        e.get("sourceID")
        for e in boss_casts
        if e.get("abilityGameID") == ULATEK_RAGE_OF_THE_SHACKLED_CAST_ID
    }
    anchors = sorted(
        e["timestamp"]
        for e in boss_casts
        if e.get("abilityGameID") == ULATEK_VENOMOUS_HEART_CAST_ID
        and e.get("type") == "cast"
    )
    roster_ids = set(actor_lookup)
    real_casts = [
        e for e in casts if e.get("type") == "cast" and e.get("sourceID") in roster_ids
    ]

    def _bucket(target_id: Any) -> str:
        if target_id in heart_ids:
            return "heart"
        if target_id in boss_ids:
            return "boss"
        if target_id in roster_ids:
            return "friendly"
        if isinstance(target_id, int) and target_id > 0:
            return "other"
        return "untargeted"

    burns = []
    for index, anchor in enumerate(anchors, start=1):
        next_anchor = anchors[index] if index < len(anchors) else None
        end = anchor + ULATEK_BURN_WINDOW_MS
        if next_anchor is not None:
            end = min(end, next_anchor)
        rows: dict[str, dict[str, Any]] = {
            r["name"]: {
                "player": r["name"],
                "class": r.get("class"),
                "heart": 0,
                "boss": 0,
                "other": 0,
                "friendly": 0,
                "untargeted": 0,
                "total": 0,
                "casts": [],
                "dead_before": False,
                "died_at_ms": None,
            }
            for r in roster
        }
        for event in real_casts:
            ts = event["timestamp"]
            if ts < anchor or ts >= end:
                continue
            actor = actor_lookup.get(event["sourceID"])
            if actor is None or actor["name"] not in rows:
                continue
            row = rows[actor["name"]]
            bucket = _bucket(event.get("targetID"))
            row[bucket] += 1
            row["total"] += 1
            row["casts"].append(
                {
                    "name": event.get("ability_name"),
                    "ability_id": event.get("abilityGameID"),
                    "icon": event.get("ability_icon"),
                    "bucket": bucket,
                    "timestamp_ms": ts,
                }
            )
        for name, row in rows.items():
            death = deaths_by_player.get(name)
            if death is None:
                continue
            death_ms = death["timestamp_ms"]
            if anchor < death_ms < end:
                row["died_at_ms"] = death_ms
            elif death_ms <= anchor and row["total"] == 0:
                row["dead_before"] = True
        players = sorted(
            rows.values(),
            key=lambda r: (-r["heart"], -r["total"], r["dead_before"], r["player"]),
        )
        burns.append(
            {
                "index": index,
                "start_ms": anchor,
                "end_ms": end,
                "duration_ms": end - anchor,
                "players": players,
            }
        )
    return burns


# Ula'tek-specific: Spectral Coils (the "Gore Rattle" tail soak). The Tail casts a pair of coil
# slams a few seconds apart; half the raid soaks the first, the other half the second, and the
# raid-wide unmitigated hit scales down with how many people were inside (confirmed against every
# ingested Heroic pull: 12 soakers -> ~408k, 9 -> ~414k, 8 -> ~443k). Early in the fight a single
# pair fires; later a burst of three pairs (six slams) fires back to back, with the two halves
# re-assigned for the burst. Every living raider is meant to soak exactly one slam of each pair.
# Hardcoded rather than officer-configurable, same reasoning as Ula'tek egg.
#
# The soak marker is the boss-applied Soul Constrictor debuff (id 1300685), applied to exactly
# that slam's soakers at the instant of its cast and lasting 6s -- which outlasts the ~3s gap to
# the next slam, so "who currently has the debuff" can't tell one slam's soakers from the next's.
# Soakers are read from the applydebuff event's own timestamp instead: confirmed against every
# ingested pull, a slam's Soul Constrictor applies land 0-250ms after its cast event, far below
# the ~2.9s minimum gap between consecutive slams.
SPECTRAL_COILS_CAST_ABILITY_ID = 1299010
SOUL_CONSTRICTOR_DEBUFF_ID = 1300685
# A Soul Constrictor applydebuff this close to a slam's cast marks that player as a soaker of it.
# Comfortably above the observed 0-250ms apply lag, comfortably below the ~2.9s minimum
# slam-to-slam gap so it can't pull in the next slam's applies.
SPECTRAL_COILS_SOAK_WINDOW_MS = 1500
# Consecutive slams more than this far apart begin a new phase -- used only to label pairs
# "Phase 1 / Phase 2" (the opening pairs vs the later six-slam burst). It doesn't affect who's
# flagged or slot inference: every living raider is expected to soak, and the two soak groups
# are fixed for the whole encounter.
SPECTRAL_COILS_PHASE_GAP_MS = 150_000


def spectral_coils_soak_pairs(
    boss_casts: list[dict[str, Any]],
    debuffs: list[dict[str, Any]],
    deaths_by_player: dict[str, dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    roster: list[dict[str, Any]],
    team_by_player: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Every Ula'tek Spectral Coils tail-soak pair, grouped two slams to a pair in cast order
    (the opening pair, then each pair of the later six-slam burst). Empty for every boss but
    Ula'tek, since SPECTRAL_COILS_CAST_ABILITY_ID / SOUL_CONSTRICTOR_DEBUFF_ID never appear
    elsewhere.

    Each entry is {phase, pair_number, flagged, first_timestamp_ms, second_timestamp_ms (None if
    the pull ended before the second slam), soaked_first, soaked_second, missed, both, dead}.
    `soaked_first`/`soaked_second` are the players Soul Constrictor was applied to at each slam
    (sorted by name). Spectral Coils hits the whole raid and the split only shares that damage
    down, so every living raider is meant to soak exactly one slam of the pair: `missed` is every
    roster member alive at the first slam who soaked neither, each tagged `slot`
    ("first"/"second"/"either") for which slam was theirs -- the slot they soaked most across the
    pull (each player's slot is fixed for the encounter), "either" on a tie or if they never
    soaked at all. `dead` is every roster member down by the first slam. `both` is
    anyone who soaked both slams (took the second while still Soul-Constricted from the first).
    soaked + missed + dead always reconciles to the full roster. `flagged` is whether the pair is
    complete (both slams landed) -- an incomplete pair yields no `missed`, since a pull that ended
    between the slams can't say who was still due.

    With `team_by_player` (see ulatek_team_assignment) every player dict also carries `team`
    ("Team 1 (blue)"/"Team 2 (orange)"/None, see ulatek_team_label), and each pair carries
    `first_slam_team`/`second_slam_team` (the majority team of that slam's soakers) -- the first
    slam is normally Team 1's, so a soaker whose `team` doesn't match their slam's team stands
    out.
    """
    slam_events = sorted(
        (
            e["timestamp"]
            for e in boss_casts
            if e.get("abilityGameID") == SPECTRAL_COILS_CAST_ABILITY_ID
            and e.get("type") == "cast"
        )
    )
    slams: list[int] = []
    for ts in slam_events:
        if not slams or ts - slams[-1] > SPECTRAL_COILS_SOAK_WINDOW_MS:
            slams.append(ts)
    if not slams:
        return []

    applies: list[tuple[int, int]] = [
        (e["timestamp"], e["targetID"])
        for e in debuffs
        if e.get("abilityGameID") == SOUL_CONSTRICTOR_DEBUFF_ID
        and e.get("type") in ("applydebuff", "refreshdebuff")
    ]

    def soakers_of(slam_ts: int) -> set[str]:
        names = set()
        for ts, target_id in applies:
            if abs(ts - slam_ts) <= SPECTRAL_COILS_SOAK_WINDOW_MS:
                actor = actor_lookup.get(target_id)
                if actor:
                    names.add(actor["name"])
        return names

    def alive_at(name: str, ts: int) -> bool:
        death = deaths_by_player.get(name)
        return not (death and death["timestamp_ms"] <= ts)

    raw_pairs = [
        (slams[i], slams[i + 1] if i + 1 < len(slams) else None)
        for i in range(0, len(slams), 2)
    ]

    # Phase = a run of pairs with no SPECTRAL_COILS_PHASE_GAP_MS-plus gap between them.
    phases: list[list[tuple[int, int | None]]] = []
    for pair in raw_pairs:
        prev_last = None
        if phases:
            last_pair = phases[-1][-1]
            prev_last = last_pair[1] if last_pair[1] is not None else last_pair[0]
        if prev_last is None or pair[0] - prev_last > SPECTRAL_COILS_PHASE_GAP_MS:
            phases.append([pair])
        else:
            phases[-1].append(pair)

    actor_lookup_by_name = {info["name"]: info for info in actor_lookup.values()}
    roster_names = {r["name"] for r in roster}

    teams = team_by_player or {}

    def _entry(name: str) -> dict[str, Any]:
        info = actor_lookup_by_name.get(name, {})
        return {
            "player": name,
            "class": info.get("class"),
            "team": ulatek_team_label(teams.get(name)),
        }

    def _majority_team(names: set[str]) -> str | None:
        picked = Counter(teams[n] for n in names if n in teams).most_common(1)
        return ulatek_team_label(picked[0][0]) if picked else None

    phase_pair_soaks = [
        [
            (soakers_of(first), soakers_of(second) if second is not None else set())
            for first, second in phase_pairs
        ]
        for phase_pairs in phases
    ]
    # Each player has one fixed slot for the whole encounter, so a missed player's slot is the
    # one they soaked most across the pull -- by majority, not set membership, since a single
    # off-assignment soak shouldn't make an otherwise-consistent player read as "either".
    first_count: Counter[str] = Counter()
    second_count: Counter[str] = Counter()
    for phase_soaks in phase_pair_soaks:
        for sf, ss in phase_soaks:
            first_count.update(sf)
            second_count.update(ss)

    def _slot_for(name: str) -> str:
        first, second = first_count[name], second_count[name]
        if first > second:
            return "first"
        if second > first:
            return "second"
        return "either"

    entries: list[dict[str, Any]] = []
    for phase_number, (phase_pairs, pair_soaks) in enumerate(
        zip(phases, phase_pair_soaks), start=1
    ):
        for pair_number, ((first, second), (sf, ss)) in enumerate(
            zip(phase_pairs, pair_soaks), start=1
        ):
            both = sorted(sf & ss)
            soaked = sf | ss
            # Spectral Coils hits everyone, and the split just shares the raid-wide damage down,
            # so every living raider is meant to soak exactly one slam of the pair. A pair is
            # only judged once both slams have landed (a pull that ended between them can't say
            # who was still due). Reconciles the whole roster: soaked + missed + dead == roster.
            complete = second is not None
            missed: list[dict[str, Any]] = []
            dead: list[dict[str, Any]] = []
            for name in sorted(roster_names - soaked):
                if not alive_at(name, first):
                    dead.append(_entry(name))
                elif complete:
                    missed.append({**_entry(name), "slot": _slot_for(name)})

            entries.append(
                {
                    "phase": phase_number,
                    "pair_number": pair_number,
                    "flagged": complete,
                    "first_timestamp_ms": first,
                    "second_timestamp_ms": second,
                    "first_slam_team": _majority_team(sf),
                    "second_slam_team": _majority_team(ss),
                    "soaked_first": sorted(
                        (_entry(n) for n in sf), key=lambda e: e["player"]
                    ),
                    "soaked_second": sorted(
                        (_entry(n) for n in ss), key=lambda e: e["player"]
                    ),
                    "missed": missed,
                    "both": [_entry(n) for n in both],
                    "dead": dead,
                }
            )
    return entries


# Ula'tek-specific: Serpent's Bite (the P3 three-target leech soak). Ula'tek casts Serpent's Bite
# (cast id 1295905), applying the Serpent's Bite debuff (id 1288879) to three players at once. A
# leech pool forms under each of the three; the rest of the raid splits into three groups and
# each group stands in one pool, taking Serpent's Bite leech ticks (damage id 1293146, ~1/s) to
# share the pool's damage down. There is no debuff on the soakers -- only the tick damage -- so
# soaking is measured in leech ticks, and which pool a soaker was in is read from position: at
# each tick the soaker is assigned to whichever of the three debuffed players they were closest
# to, comparing the nearest DamageTaken position sample to that tick's timestamp on each side
# (positions come with includeResources, see bot/wcl_positions.py). Every tick is assigned with
# no distance cutoff -- a stray tick taken between pools still lands on the nearest one -- and a
# soaker's pool is then whichever target took the majority of their ticks, so a soaker who moved
# pools mid-mechanic shows a split. Hardcoded rather than officer-configurable, same reasoning as
# the other Ula'tek mechanics.
#
# The three targeted players stand in their own pool and take its ticks too; each is shown in
# their own pool's column marked as the target, never counted as a soaker of another's pool.
SERPENTS_BITE_CAST_ABILITY_ID = 1295905
SERPENTS_BITE_DEBUFF_ID = 1288879
SERPENTS_BITE_LEECH_DAMAGE_ID = 1293146
# Serpent's Bite debuff applies more than this far apart belong to different casts: one cast's
# three applies land within ~1s of each other, consecutive casts are ~60s+ apart.
SERPENTS_BITE_OCCURRENCE_GAP_MS = 10_000
# Leech ticks up to this long after a cast's first debuff apply count toward it -- the debuff
# lasts ~15s and ticks run a few seconds past it. Comfortably below the gap to the next cast.
SERPENTS_BITE_LEECH_WINDOW_MS = 22_000


def _nearest_serpents_bite_pool(
    samples_by_id: dict[int, list[tuple[int, float, float]]],
    target_ids: list[int],
    actor_lookup: dict[int, dict[str, Any]],
    soaker_id: int,
    ts: int,
) -> str | None:
    """Name of whichever Serpent's Bite target `soaker_id` was closest to at `ts`, taking the
    nearest position sample to that timestamp on each side, or None if the soaker or every target
    lacks a usable sample there."""
    origin = _nearest_position_sample(samples_by_id.get(soaker_id), ts)
    if origin is None:
        return None
    best_name: str | None = None
    best_dist: float | None = None
    for target_id in target_ids:
        target_pos = _nearest_position_sample(samples_by_id.get(target_id), ts)
        if target_pos is None:
            continue
        dx, dy = origin[0] - target_pos[0], origin[1] - target_pos[1]
        dist = dx * dx + dy * dy
        if best_dist is None or dist < best_dist:
            best_name = actor_lookup.get(target_id, {}).get("name")
            best_dist = dist
    return best_name


def serpents_bite_soaks(
    boss_casts: list[dict[str, Any]],
    debuffs: list[dict[str, Any]],
    damage_taken: list[dict[str, Any]],
    deaths_by_player: dict[str, dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    roster: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every Ula'tek Serpent's Bite occurrence (the P3 three-target leech soak), one entry per
    cast in cast order. Empty for every boss but Ula'tek, since SERPENTS_BITE_DEBUFF_ID /
    SERPENTS_BITE_LEECH_DAMAGE_ID never appear elsewhere.

    Each entry is {occurrence, timestamp_ms, flagged, total_ticks, soaker_count, circles,
    not_soaked, dead}. `circles` is the three pools in debuff-apply order, each {target: {player,
    class}, target_ticks, target_damage, soakers}: `soakers` is every non-target player whose
    leech ticks landed mostly in this pool ({player, class, ticks, damage}), most ticks first
    then by name; `target_ticks`/`target_damage` is what the targeted player took standing in
    their own pool. A soaker whose position never resolves at any of their ticks is still counted,
    assigned to the first pool. `not_soaked` is every roster member alive at the cast who took no
    leech tick at all (empty when `flagged` is False -- a cast at a wipe with no ticks anywhere
    can't say who was due); `dead` is every roster member down by the cast. soakers + targets +
    not_soaked + dead reconciles to the full roster. `flagged` is whether any leech tick landed.
    """
    if not any(
        e.get("abilityGameID") == SERPENTS_BITE_CAST_ABILITY_ID
        and e.get("type") == "cast"
        for e in boss_casts
    ):
        return []

    applies = sorted(
        (e["timestamp"], e["targetID"])
        for e in debuffs
        if e.get("abilityGameID") == SERPENTS_BITE_DEBUFF_ID
        and e.get("type") in ("applydebuff", "refreshdebuff")
    )
    if not applies:
        return []

    occurrences: list[list[tuple[int, int]]] = []
    for ts, target_id in applies:
        if (
            occurrences
            and ts - occurrences[-1][-1][0] <= SERPENTS_BITE_OCCURRENCE_GAP_MS
        ):
            occurrences[-1].append((ts, target_id))
        else:
            occurrences.append([(ts, target_id)])

    samples_by_id = _position_samples_by_id(damage_taken)
    leech_ticks = sorted(
        (e["timestamp"], e["targetID"], float(e.get("amount") or 0))
        for e in damage_taken
        if e.get("abilityGameID") == SERPENTS_BITE_LEECH_DAMAGE_ID
        and e.get("targetID") is not None
    )

    actor_id_by_name = {info["name"]: aid for aid, info in actor_lookup.items()}
    roster_names = {r["name"] for r in roster}

    def _entry(name: str) -> dict[str, Any]:
        info = actor_lookup.get(actor_id_by_name.get(name, -1), {})
        return {"player": name, "class": info.get("class")}

    def _alive_at(name: str, ts: int) -> bool:
        death = deaths_by_player.get(name)
        return not (death and death["timestamp_ms"] <= ts)

    entries: list[dict[str, Any]] = []
    for occ_number, cluster in enumerate(occurrences, start=1):
        t0 = cluster[0][0]
        target_ids: list[int] = []
        for _, target_id in cluster:
            if target_id not in target_ids:
                target_ids.append(target_id)
        target_names = [
            actor_lookup[t]["name"] for t in target_ids if t in actor_lookup
        ]
        window_end = t0 + SERPENTS_BITE_LEECH_WINDOW_MS
        ticks = [
            (ts, target_id, amount)
            for ts, target_id, amount in leech_ticks
            if t0 - 1000 <= ts <= window_end
        ]

        pool_ticks: dict[str, Counter] = defaultdict(Counter)
        total_ticks_by_player: Counter = Counter()
        damage_by_player: dict[str, float] = defaultdict(float)
        for ts, target_id, amount in ticks:
            actor = actor_lookup.get(target_id)
            if actor is None:
                continue
            name = actor["name"]
            total_ticks_by_player[name] += 1
            damage_by_player[name] += amount
            pool = _nearest_serpents_bite_pool(
                samples_by_id, target_ids, actor_lookup, target_id, ts
            )
            if pool is not None:
                pool_ticks[name][pool] += 1

        fallback_pool = target_names[0] if target_names else None
        pool_by_player = {
            name: (
                counts.most_common(1)[0][0]
                if (counts := pool_ticks.get(name))
                else fallback_pool
            )
            for name in total_ticks_by_player
        }

        circles: list[dict[str, Any]] = []
        for target_name in target_names:
            soakers = [
                {
                    **_entry(name),
                    "ticks": total_ticks_by_player[name],
                    "damage": round(damage_by_player[name]),
                }
                for name in total_ticks_by_player
                if name not in target_names and pool_by_player.get(name) == target_name
            ]
            soakers.sort(key=lambda s: (-s["ticks"], s["player"]))
            circles.append(
                {
                    "target": _entry(target_name),
                    "target_ticks": total_ticks_by_player.get(target_name, 0),
                    "target_damage": round(damage_by_player.get(target_name, 0)),
                    "soakers": soakers,
                }
            )

        soaked_names = set(total_ticks_by_player)
        not_soaked: list[dict[str, Any]] = []
        dead: list[dict[str, Any]] = []
        for name in sorted(roster_names - soaked_names - set(target_names)):
            if not _alive_at(name, t0):
                dead.append(_entry(name))
            elif ticks:
                # With no leech tick anywhere the pull ended at the cast -- can't say who was due.
                not_soaked.append(_entry(name))

        entries.append(
            {
                "occurrence": occ_number,
                "timestamp_ms": t0,
                "flagged": bool(ticks),
                "total_ticks": len(ticks),
                "soaker_count": len(soaked_names - set(target_names)),
                "circles": circles,
                "not_soaked": not_soaked,
                "dead": dead,
            }
        )
    return entries


# Ula'tek-specific: Grasping Fangs (the tethers). Two Doomscale Wardens each cast Grasping Fangs
# (cast id 1301117), applying the Grasping Fangs debuff (id 1311611) to three players each. A
# tethered player breaks their tether by running out ("snaps" it); the break removes Grasping
# Fangs and adds one stack of the raid-wide Blight Vein DoT (id 1311609) to everyone. Blight Vein
# expires off the whole raid together ~6s after its last stack, so the raid snaps in controlled
# batches and lets Blight Vein fall off between them rather than stacking it too high at once
# (an uncontrolled snap of all six was the cause of several wipes -- Blight Vein reached 6 stacks
# and ticked the raid down). This surfaces the timing, not a pass/fail: how spread out the snaps
# are, how long after the tether spawned each player broke it, and how soon after Blight Vein
# dropped the next batch went.
#
# Side (which Warden) is derived from the apply timestamp: each Warden's cast lands its three
# applies together, and the two casts are normally 0.4-1.6s apart. When the two casts fire within
# a few ms of each other the six applies are one indivisible batch and the log carries no
# per-player Warden signal (Grasping Fangs' debuff sourceID is a shared pseudo-source, its damage
# is environment-sourced), so `sides_known` is False and all six are shown as one group.
GRASPING_FANGS_DEBUFF_ID = 1311611
BLIGHT_VEIN_DEBUFF_ID = 1311609
# Grasping Fangs applies more than this far apart belong to different Wardens (real gap between
# the two casts is 0.4-1.6s; a simultaneous double-cast is 0-1ms, well under this).
GRASPING_FANGS_SIDE_GAP_MS = 200
# A fresh set of Grasping Fangs applies this long after the previous set starts a new occurrence.
GRASPING_FANGS_OCCURRENCE_GAP_MS = 60_000
# Near-simultaneous Blight Vein debuff events are grouped within this window (WCL logs a snap's
# raid-wide stack change as a burst of per-player events a few ms apart).
BLIGHT_VEIN_CLUSTER_MS = 300
# A Blight Vein removedebuff cluster covering at least this many distinct players is the DoT
# expiring off the whole raid at once; scattered single removes from individual deaths never
# cluster this large.
BLIGHT_VEIN_DROP_MIN_PLAYERS = 8


def _cluster_sorted(values: list[int], window: int) -> list[list[int]]:
    """Group a sorted list of timestamps into runs where each is within `window` of the run's
    previous entry.
    """
    runs: list[list[int]] = []
    for v in sorted(values):
        if runs and v - runs[-1][-1] <= window:
            runs[-1].append(v)
        else:
            runs.append([v])
    return runs


def _grasping_fangs_side_labels(
    run_members: list[list[dict[str, Any]]],
    sides_known: bool,
    team_by_player: dict[str, str] | None,
) -> list[str]:
    """Label for each Grasping Fangs side-run: "Team 1 (blue)" / "Team 2 (orange)" (from
    `team_by_player` when the two runs map to distinct teams by member majority, see
    ulatek_team_label), else "Side 1" / "Side 2", or "Tethered" when the two Wardens can't be
    told apart (`sides_known` False)."""
    if not sides_known:
        return ["Tethered" for _ in run_members]
    default = [f"Side {i}" for i in range(1, len(run_members) + 1)]
    if not team_by_player or len(run_members) != 2:
        return default
    picked = [
        Counter(
            team_by_player[p["player"]]
            for p in members
            if p["player"] in team_by_player
        ).most_common(1)
        for members in run_members
    ]
    majorities = [m[0][0] if m else None for m in picked]
    if majorities[0] and majorities[1] and majorities[0] != majorities[1]:
        return [ulatek_team_label(m) for m in majorities]
    return default


def grasping_fangs_timeline(
    debuffs: list[dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    roster: list[dict[str, Any]],
    team_by_player: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """One entry per Ula'tek Grasping Fangs tether occurrence, as a merged snap / Blight-Vein
    timeline. Empty for every boss but Ula'tek, since GRASPING_FANGS_DEBUFF_ID never appears
    elsewhere.

    Each entry is {occurrence, spawn_timestamp_ms, sides_known, sides, unsnapped, batches,
    peak_blight_vein_stack, tethered, snapped}. `sides` is one or two groups of
    {label, spawn_offset_ms, players:[{player,class}]} -- two when the Wardens' casts were far
    enough apart to tell them apart (see GRASPING_FANGS_SIDE_GAP_MS), one labelled "Tethered"
    when they cast together and the log can't split them (`sides_known` False). With
    `team_by_player` (see ulatek_team_assignment) the two sides are named "Team 1 (blue)" /
    "Team 2 (orange)" by member majority instead of "Side 1" / "Side 2", so they line up with
    the egg and Spectral Coils views; the fallback names are used when it isn't supplied or the
    two sides don't map to distinct teams.

    `batches` splits the breaks at each raid-wide Blight Vein drop:
    [{number, snaps, drop, start_since_spawn_ms, end_since_spawn_ms}], where `snaps` is
    [{player, class, side, timestamp_ms, since_spawn_ms, since_prev_snap_ms, since_dot_drop_ms,
    blight_vein_stack}] and `drop` is {timestamp_ms, since_spawn_ms, stack_cleared} or None if the
    pull ended before Blight Vein fell off. `start/end_since_spawn_ms` are the batch's window on a
    spawn-relative timeline (start = the previous drop or 0; end = this batch's drop or `span_ms`,
    the occurrence's full spawn-relative length). `since_prev_snap_ms` is set for every snap after
    the first in its batch; `since_dot_drop_ms` only on the first snap of batch 2+.
    `blight_vein_stack` is the raid's Blight Vein stack right after that snap (its position in the
    batch -- confirmed against every ingested pull to match the debuff's own logged stack value).
    `peak_blight_vein_stack` is the highest that reached. `unsnapped` is tethered players whose
    Grasping Fangs was never removed (died holding it, or the pull ended).
    """
    applies = sorted(
        (
            e
            for e in debuffs
            if e.get("abilityGameID") == GRASPING_FANGS_DEBUFF_ID
            and e.get("type") == "applydebuff"
        ),
        key=lambda e: e["timestamp"],
    )
    if not applies:
        return []
    removes = sorted(
        (
            e
            for e in debuffs
            if e.get("abilityGameID") == GRASPING_FANGS_DEBUFF_ID
            and e.get("type") == "removedebuff"
        ),
        key=lambda e: e["timestamp"],
    )
    bv_removes = sorted(
        (
            e
            for e in debuffs
            if e.get("abilityGameID") == BLIGHT_VEIN_DEBUFF_ID
            and e.get("type") == "removedebuff"
        ),
        key=lambda e: e["timestamp"],
    )
    roster_names = {r["name"] for r in roster}

    def _name(actor_id: int) -> str | None:
        actor = actor_lookup.get(actor_id)
        return actor["name"] if actor else None

    def _entry(actor_id: int) -> dict[str, Any] | None:
        actor = actor_lookup.get(actor_id)
        if actor is None or actor["name"] not in roster_names:
            return None
        return {"player": actor["name"], "class": actor.get("class")}

    # Split applies into occurrences, then each occurrence into one or two sides by apply time.
    occurrences: list[list[dict[str, Any]]] = []
    for event in applies:
        if (
            occurrences
            and event["timestamp"] - occurrences[-1][-1]["timestamp"]
            > GRASPING_FANGS_OCCURRENCE_GAP_MS
        ):
            occurrences.append([event])
        else:
            if not occurrences:
                occurrences.append([])
            occurrences[-1].append(event)

    drop_times = [
        run[0]
        for run in _cluster_sorted(
            [e["timestamp"] for e in bv_removes], BLIGHT_VEIN_CLUSTER_MS
        )
        if len(
            {e["targetID"] for e in bv_removes if run[0] <= e["timestamp"] <= run[-1]}
        )
        >= BLIGHT_VEIN_DROP_MIN_PLAYERS
    ]

    entries: list[dict[str, Any]] = []
    for occ_number, occ_applies in enumerate(occurrences, start=1):
        spawn_ts = occ_applies[0]["timestamp"]
        end_ts = occ_applies[-1]["timestamp"] + GRASPING_FANGS_OCCURRENCE_GAP_MS
        side_runs = _cluster_sorted(
            [e["timestamp"] for e in occ_applies], GRASPING_FANGS_SIDE_GAP_MS
        )
        sides_known = len(side_runs) >= 2
        run_members = [
            [
                entry
                for e in occ_applies
                if run[0] <= e["timestamp"] <= run[-1]
                for entry in (_entry(e["targetID"]),)
                if entry is not None
            ]
            for run in side_runs
        ]
        labels = _grasping_fangs_side_labels(run_members, sides_known, team_by_player)
        sides: list[dict[str, Any]] = []
        player_side: dict[str, str] = {}
        for run, members, label in zip(side_runs, run_members, labels):
            for mm in members:
                player_side[mm["player"]] = label
            sides.append(
                {
                    "label": label,
                    "spawn_offset_ms": run[0] - spawn_ts,
                    "players": sorted(members, key=lambda p: p["player"]),
                }
            )
        sides.sort(key=lambda s: s["label"])

        occ_removes = [r for r in removes if spawn_ts <= r["timestamp"] <= end_ts]
        occ_drops = [d for d in drop_times if spawn_ts <= d <= end_ts]
        timeline = sorted(
            [
                {"kind": "snap", "ts": r["timestamp"], "actor_id": r["targetID"]}
                for r in occ_removes
            ]
            + [{"kind": "dot_drop", "ts": d} for d in occ_drops],
            key=lambda e: e["ts"],
        )

        batches: list[dict[str, Any]] = [{"number": 1, "snaps": [], "drop": None}]
        peak = 0
        prev_snap_ts: int | None = None
        last_drop_ts: int | None = None
        for item in timeline:
            rel = item["ts"] - spawn_ts
            if item["kind"] == "dot_drop":
                batches[-1]["drop"] = {
                    "timestamp_ms": item["ts"],
                    "since_spawn_ms": rel,
                    "stack_cleared": len(batches[-1]["snaps"]),
                }
                batches.append({"number": len(batches) + 1, "snaps": [], "drop": None})
                prev_snap_ts = None
                last_drop_ts = item["ts"]
                continue
            entry = _entry(item["actor_id"])
            if entry is None:
                continue
            stack = len(batches[-1]["snaps"]) + 1
            peak = max(peak, stack)
            batches[-1]["snaps"].append(
                {
                    "player": entry["player"],
                    "class": entry["class"],
                    "side": player_side.get(entry["player"]),
                    "timestamp_ms": item["ts"],
                    "since_spawn_ms": rel,
                    "since_prev_snap_ms": (
                        item["ts"] - prev_snap_ts if prev_snap_ts is not None else None
                    ),
                    "since_dot_drop_ms": (
                        item["ts"] - last_drop_ts
                        if last_drop_ts is not None and prev_snap_ts is None
                        else None
                    ),
                    "blight_vein_stack": stack,
                }
            )
            prev_snap_ts = item["ts"]

        # A trailing empty batch (a drop was the last event) carries nothing -- drop it.
        if not batches[-1]["snaps"] and batches[-1]["drop"] is None:
            batches.pop()

        # Offsets from spawn for a horizontal timeline: the occurrence's full span, and each
        # batch's [start, end] window (start = the previous drop, or 0 for batch 1; end = this
        # batch's own drop, or the span when the pull ended before it dropped).
        span_ms = max(
            (
                e["since_spawn_ms"]
                for b in batches
                for e in ([b["drop"]] if b["drop"] else []) + b["snaps"]
            ),
            default=0,
        )
        cursor = 0
        for b in batches:
            b["start_since_spawn_ms"] = cursor
            b["end_since_spawn_ms"] = (
                b["drop"]["since_spawn_ms"] if b["drop"] else span_ms
            )
            cursor = b["end_since_spawn_ms"]

        snapped_names = {
            _name(r["targetID"])
            for r in occ_removes
            if _name(r["targetID"]) in roster_names
        }
        unsnapped = sorted(
            (
                e
                for s in sides
                for e in s["players"]
                if e["player"] not in snapped_names
            ),
            key=lambda p: p["player"],
        )
        entries.append(
            {
                "occurrence": occ_number,
                "spawn_timestamp_ms": spawn_ts,
                "sides_known": sides_known,
                "sides": sides,
                "unsnapped": unsnapped,
                "batches": batches,
                "span_ms": span_ms,
                "peak_blight_vein_stack": peak,
                "tethered": sum(len(s["players"]) for s in sides),
                "snapped": len(snapped_names),
            }
        )
    return entries


# Ula'tek-specific: the raid runs the whole fight as two fixed teams, and the same two teams do
# Grasping Fangs (one Warden tethers each), Spectral Coils (one team soaks the first slam of
# every pair, the other the second) and the intermission group split. ulatek_team_assignment is
# the shared naming:
#   * the ROSTER (which ~23 players are on which team) comes from the intermission position
#     split -- the two blobs the raid physically breaks into, which cover essentially everyone.
#   * the ORIENTATION (which blob is "Team 1") comes from Grasping Fangs: Team 1 is the blob
#     holding the players who break their tethers first. With no usable tether occurrence it
#     falls back to whichever blob did more of the Spectral Coils first slams.
#   * with no intermission at all it falls back to the Spectral Coils split alone (first-slam
#     soakers as Team 1) -- weaker, and the roster is only whoever soaked.
# Returns {player_name: "Team 1" | "Team 2"}, or {} when none of those landed. Assignments
# rarely differ between mechanics (a player sent to the wrong side one night shows as the "wrong"
# team wherever it doesn't match, which is expected, not a bug).
def _teams_from_tethers(tethers: list[dict[str, Any]]) -> dict[str, str]:
    """Partial team map from the first Grasping Fangs occurrence with two identifiable sides and
    a snap recorded for each: the side whose members break (median snap time) earlier is Team 1.
    Only the six tethered players -- used to orient the full roster, not as the roster itself."""
    for occ in tethers:
        if not occ.get("sides_known") or len(occ.get("sides", [])) != 2:
            continue
        snap_ts: dict[str, list[int]] = defaultdict(list)
        for batch in occ["batches"]:
            for snap in batch["snaps"]:
                if snap.get("side"):
                    snap_ts[snap["side"]].append(snap["timestamp_ms"])
        labels = [s["label"] for s in occ["sides"]]
        if not all(snap_ts.get(lbl) for lbl in labels):
            continue
        ordered = sorted(
            labels,
            key=lambda lbl: sorted(snap_ts[lbl])[len(snap_ts[lbl]) // 2],
        )
        team_by_player: dict[str, str] = {}
        for team_number, lbl in enumerate(ordered, start=1):
            side = next(s for s in occ["sides"] if s["label"] == lbl)
            for player in side["players"]:
                team_by_player[player["player"]] = f"Team {team_number}"
        return team_by_player
    return {}


def _soak_first_players(pairs: list[dict[str, Any]]) -> set[str]:
    """Players who soaked the first Spectral Coils slam more often than the second across the
    pull -- one team's slot."""
    votes: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for pair in pairs:
        for player in pair.get("soaked_first", []):
            votes[player["player"]][0] += 1
        for player in pair.get("soaked_second", []):
            votes[player["player"]][1] += 1
    return {
        name for name, (first, second) in votes.items() if first >= second and first
    }


def _teams_from_soaks(pairs: list[dict[str, Any]]) -> dict[str, str]:
    """Last-resort full team map from Spectral Coils alone (no intermission to split on):
    first-slam soakers are Team 1, second-slam Team 2."""
    first = _soak_first_players(pairs)
    both: set[str] = set()
    for pair in pairs:
        for player in pair.get("soaked_first", []) + pair.get("soaked_second", []):
            both.add(player["player"])
    return {name: ("Team 1" if name in first else "Team 2") for name in both}


def ulatek_team_label(team: str | None) -> str | None:
    """ "Team 1" -> "Team 1 (blue)", "Team 2" -> "Team 2 (orange)"; anything else unchanged. The
    colour word is the raid's own name for each team, shown everywhere the team is displayed."""
    return {"Team 1": "Team 1 (blue)", "Team 2": "Team 2 (orange)"}.get(team, team)


def _team_one_blob(
    blob_members: list[list[str]],
    tether_teams: dict[str, str],
    soak_first: set[str],
) -> int:
    """Which of the two intermission blobs (0 or 1) is Team 1: the one holding more players who
    break their tethers first, or -- with no tether data -- more first-slam soakers. Ties (and
    no signal at all) keep blob 0, the lower-coordinate side."""
    if tether_teams:
        scores = [
            sum(1 for n in members if tether_teams.get(n) == "Team 1")
            for members in blob_members
        ]
    else:
        scores = [
            sum(1 for n in members if n in soak_first) for members in blob_members
        ]
    return 1 if scores[1] > scores[0] else 0


def ulatek_team_assignment(
    debuffs: list[dict[str, Any]],
    damage_taken: list[dict[str, Any]],
    boss_casts: list[dict[str, Any]],
    deaths_by_player: dict[str, dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    roster: list[dict[str, Any]],
) -> dict[str, str]:
    """{player_name: "Team 1" | "Team 2"} for Ula'tek's two fixed raid teams -- see the module
    comment above for how the roster (intermission split) and orientation (tether-break order,
    Spectral Coils fallback) are decided. Empty for every boss but Ula'tek and for a pull that
    landed none of those mechanics. Passed into grasping_fangs_timeline /
    spectral_coils_soak_pairs / ulatek_egg_pickups so all three name the same players the same
    way.
    """
    blob_of = _intermission_teams(
        debuffs, damage_taken, deaths_by_player, actor_lookup, roster
    )
    pairs = spectral_coils_soak_pairs(
        boss_casts, debuffs, deaths_by_player, actor_lookup, roster
    )
    if blob_of is None:
        return _teams_from_soaks(pairs)
    tether_teams = _teams_from_tethers(
        grasping_fangs_timeline(debuffs, actor_lookup, roster)
    )
    blob_members = [
        [n for n, b in blob_of.items() if b == 0],
        [n for n, b in blob_of.items() if b == 1],
    ]
    team_one = _team_one_blob(blob_members, tether_teams, _soak_first_players(pairs))
    return {
        name: ("Team 1" if blob == team_one else "Team 2")
        for name, blob in blob_of.items()
    }


def _intermission_teams(
    debuffs: list[dict[str, Any]],
    damage_taken: list[dict[str, Any]],
    deaths_by_player: dict[str, dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    roster: list[dict[str, Any]],
) -> dict[str, int] | None:
    """{player: 0 or 1} for the intermission wave's two position blobs (0 the lower-coordinate
    side), or None if no Malignant Shell wave blob-split. This is the raid's actual team split;
    ulatek_team_assignment just orients it into Team 1 / Team 2."""
    name_by_id = {aid: a["name"] for aid, a in actor_lookup.items()}
    id_by_name = {a["name"]: aid for aid, a in actor_lookup.items()}
    roster_names = {r["name"] for r in roster}
    samples_by_id = _position_samples_by_id(damage_taken)
    for wave in _egg_apply_clusters(debuffs):
        if (
            len(_egg_wave_holders(wave, name_by_id, roster_names))
            < ULATEK_EGG_INTERMISSION_MIN_HOLDERS
        ):
            continue
        assignment, sides_known = _egg_wave_blob_assignment(
            wave, samples_by_id, deaths_by_player, roster, name_by_id, id_by_name
        )
        if sides_known:
            return assignment
    return None


# Twin Fangs-specific: Group Soak (ability id 1290662, officer display name "Group soak" via
# AbilityDisplayName) hits the raid three times in succession, a different subgroup each time --
# soaking it a second time kills that raider, so who lands in which of the three waves is a raid
# assignment worth checking, not an avoidable-damage mistake. Hardcoded rather than officer-
# configurable via BossFlaggedAbility, same reasoning as Dawn Crystal/Ula'tek egg/Mephitic Thrash.
GROUP_SOAK_ABILITY_ID = 1290662
# Confirmed against a real ingested pull (fight 1359, "The Twin Fangs"): hits landing on the
# same wave's subgroup are 0-12ms apart, the next wave of the same occurrence follows
# 1497-2010ms later, and separate occurrences of the mechanic are 64000ms+ apart. Set comfortably
# above the observed intra-wave gap, comfortably below the ~1.5s gap to the next wave.
GROUP_SOAK_WAVE_WINDOW_MS = 100


def group_soak_sequences(
    damage_taken: list[dict[str, Any]],
    deaths_by_player: dict[str, dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    roster: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every occurrence of Twin Fangs' Group Soak, grouped into three-wave sequences (the
    ability firing three times in succession, spreading the raid across three subgroups).
    Empty for every boss but Twin Fangs, since GROUP_SOAK_ABILITY_ID never appears elsewhere.

    Damage events within GROUP_SOAK_WAVE_WINDOW_MS of each other are one wave; every three
    consecutive waves are one occurrence (a wipe mid-mechanic can leave a trailing occurrence
    with fewer than three). Each occurrence carries, alongside its three waves, `missed_entirely`
    (roster members hit by none of the three waves despite being alive when the occurrence began
    -- a real assignment miss) and `dead` (roster members hit by none of the three waves because
    they were already dead when it began, via deaths_by_player keyed by player name -- listed
    separately so a wipe/earlier death doesn't read as a wrong-group assignment).
    """
    events = [
        e for e in damage_taken if e.get("abilityGameID") == GROUP_SOAK_ABILITY_ID
    ]
    if not events:
        return []
    events = sorted(events, key=lambda e: e["timestamp"])

    waves: list[list[dict[str, Any]]] = []
    for event in events:
        if (
            waves
            and event["timestamp"] - waves[-1][-1]["timestamp"]
            <= GROUP_SOAK_WAVE_WINDOW_MS
        ):
            waves[-1].append(event)
        else:
            waves.append([event])

    wave_summaries = []
    for wave_events in waves:
        soaked_ids = {e["targetID"] for e in wave_events}
        soaked = sorted(
            (
                {
                    "player": actor_lookup[tid]["name"],
                    "class": actor_lookup[tid].get("class"),
                }
                for tid in soaked_ids
                if tid in actor_lookup
            ),
            key=lambda p: p["player"],
        )
        timestamp_ms = wave_events[0]["timestamp"]
        wave_summaries.append({"timestamp_ms": timestamp_ms, "soaked": soaked})

    sequences = []
    for i in range(0, len(wave_summaries), 3):
        chunk = wave_summaries[i : i + 3]
        for wave_number, wave in enumerate(chunk, start=1):
            wave["wave_number"] = wave_number
        first_ts = chunk[0]["timestamp_ms"]
        soaked_anywhere = {p["player"] for wave in chunk for p in wave["soaked"]}
        not_soaked = [r for r in roster if r["name"] not in soaked_anywhere]
        # Dead if already dead before this occurrence's first wave; otherwise a real assignment
        # miss, even for someone who dies mid-occurrence before their assigned wave comes up.
        missed_entirely = sorted(
            (
                {"player": r["name"], "class": r["class"]}
                for r in not_soaked
                if not (
                    r["name"] in deaths_by_player
                    and deaths_by_player[r["name"]]["timestamp_ms"] <= first_ts
                )
            ),
            key=lambda p: p["player"],
        )
        dead = sorted(
            (
                {"player": r["name"], "class": r["class"]}
                for r in not_soaked
                if r["name"] in deaths_by_player
                and deaths_by_player[r["name"]]["timestamp_ms"] <= first_ts
            ),
            key=lambda p: p["player"],
        )
        sequences.append(
            {
                "start_timestamp_ms": first_ts,
                "waves": chunk,
                "missed_entirely": missed_entirely,
                "dead": dead,
            }
        )
    return sequences


# Twin Fangs Mythic-only: right after each Ravenous Feast (GROUP_SOAK_ABILITY_ID) knocks its three
# groups away -- 1st wave Left, 2nd Right, 3rd Middle -- each group soaks healing from a font at
# its spot until it disappears. Standing in a font applies/refreshes the Tainted Blood debuff about
# every 500ms, so each apply/refresh is counted as one soak tick. Tainted Blood always comes from
# the same source actor, so it can't say which font was soaked; that's read from positions
# instead. Confirmed across every ingested Mythic pull: every tick lands within ~15s of the
# Feast's first hit, and Tainted Blood never appears on Heroic.
TAINTED_BLOOD_DEBUFF_ID = 1310102
FONT_SOAK_WINDOW_MS = 20_000
# A tick can land a moment before the Feast's first hit is logged.
FONT_SOAK_LEAD_MS = 1_000
FONT_SIDES = ("Left", "Right", "Middle")


def _font_side_centroids(
    tick_positions: list[tuple[int, tuple[float, float]]], side_by_id: dict[int, str]
) -> dict[str, tuple[float, float]]:
    """Each side's soak spot for one Feast: the median position of the ticks taken by players
    knocked to that side. Sides whose players have no positioned tick are left out."""
    by_side: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for target_id, xy in tick_positions:
        if target_id in side_by_id:
            by_side[side_by_id[target_id]].append(xy)
    return {
        side: (median(p[0] for p in points), median(p[1] for p in points))
        for side, points in by_side.items()
    }


def _nearest_font_side(
    centroids: dict[str, tuple[float, float]], xy: tuple[float, float]
) -> str:
    return min(
        centroids,
        key=lambda s: (centroids[s][0] - xy[0]) ** 2 + (centroids[s][1] - xy[1]) ** 2,
    )


def twin_fangs_font_soaks(
    soak_sequences: list[dict[str, Any]],
    debuffs: list[dict[str, Any]],
    damage_taken: list[dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    roster: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Per Ravenous Feast, who soaked which font and for how many Tainted Blood ticks. Empty
    unless Tainted Blood is present (Mythic Twin Fangs only).

    Built on group_soak_sequences: a player's assigned side is the wave that hit them (see
    FONT_SIDES). Where they actually soaked is read from positions: each tick is placed at their
    nearest position sample (_nearest_position_sample), each side's soak spot is the median of
    its own players' tick positions (_font_side_centroids), and every tick counts toward the
    nearest spot. Spots are recomputed per Feast because the fight moves: the same side sits at
    different coordinates later in the pull. Someone knocked Middle who soaked at the Right font
    shows up as soaked_side differing from their column's side (this happened repeatedly for one
    player across the ingested pulls, so it's a real pattern, not position noise).

    Returns one entry per complete (three-wave) Feast: {occurrence, timestamp_ms, total_ticks,
    sides: [{side, players: [{player, class, ticks, soaked_side, knocked}, ...]}, ...], dead}.
    A player sits in the column of the side they were knocked to; someone who wasn't hit by
    this Feast but still soaked (knocked False) sits in the column of the font they soaked at.
    soaked_side is the side most of their ticks landed at, None with no positioned tick; a
    knocked player with 0 ticks still appears (they didn't soak). Players sorted by ticks
    descending then name. dead is group_soak_sequences' own dead list for that Feast.
    """
    ticks = sorted(
        (e["timestamp"], e["targetID"])
        for e in debuffs
        if e.get("abilityGameID") == TAINTED_BLOOD_DEBUFF_ID
        and e.get("type") in ("applydebuff", "refreshdebuff")
    )
    if not ticks:
        return []

    samples_by_id = _position_samples_by_id(damage_taken)
    id_by_name = {r["name"]: r["id"] for r in roster}
    roster_by_id = {r["id"]: r for r in roster}
    feasts = [seq for seq in soak_sequences if len(seq["waves"]) == 3]

    entries = []
    for occurrence, seq in enumerate(feasts, start=1):
        t0 = seq["start_timestamp_ms"]
        side_by_id = {
            id_by_name[p["player"]]: FONT_SIDES[wave["wave_number"] - 1]
            for wave in seq["waves"]
            for p in wave["soaked"]
            if p["player"] in id_by_name
        }
        window = [
            (ts, tid)
            for ts, tid in ticks
            if t0 - FONT_SOAK_LEAD_MS <= ts <= t0 + FONT_SOAK_WINDOW_MS
            and tid in roster_by_id
        ]
        tick_positions = [
            (tid, xy)
            for ts, tid in window
            if (xy := _nearest_position_sample(samples_by_id.get(tid), ts)) is not None
        ]
        centroids = _font_side_centroids(tick_positions, side_by_id)
        ticks_by_id = Counter(tid for _, tid in window)
        sides_by_id: dict[int, Counter] = defaultdict(Counter)
        if centroids:
            for tid, xy in tick_positions:
                sides_by_id[tid][_nearest_font_side(centroids, xy)] += 1

        columns: dict[str, list[dict[str, Any]]] = {side: [] for side in FONT_SIDES}
        for tid in set(side_by_id) | set(ticks_by_id):
            soaked = sides_by_id[tid].most_common(1)
            soaked_side = soaked[0][0] if soaked else None
            column = side_by_id.get(tid, soaked_side)
            if column is None:
                continue
            columns[column].append(
                {
                    "player": roster_by_id[tid]["name"],
                    "class": roster_by_id[tid]["class"],
                    "ticks": ticks_by_id[tid],
                    "soaked_side": soaked_side,
                    "knocked": tid in side_by_id,
                }
            )
        for players in columns.values():
            players.sort(key=lambda p: (-p["ticks"], p["player"]))
        entries.append(
            {
                "occurrence": occurrence,
                "timestamp_ms": t0,
                "total_ticks": len(window),
                "sides": [
                    {"side": side, "players": columns[side]} for side in FONT_SIDES
                ],
                "dead": seq["dead"],
            }
        )
    return entries


def group_soak_death_context(
    soak_sequences: list[dict[str, Any]],
    deaths_by_player: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """For every roster member killed by Group Soak itself (killing_ability_id ==
    GROUP_SOAK_ABILITY_ID -- always their second hit, since a first soak is a normal
    assignment and only a second one kills), which of the three waves in that occurrence
    killed them and who else soaked that same wave alongside them.

    Matched by finding, across every sequence's waves, the one the player appears in whose
    timestamp_ms is closest to their death's own timestamp_ms: a player who dies to Group Soak
    appears in two different waves' soaked lists (their survivable first hit and their fatal
    second one), so proximity to the death -- not mere membership -- is what picks out the
    fatal one.

    Returns {player: {wave_number, co_soakers: [{player, class}, ...]}}, co_soakers excluding
    the dead player and sorted by name. Empty for every boss but Twin Fangs, and omits any
    Group Soak death that can't be matched to a wave (shouldn't happen on a real pull).
    """
    context: dict[str, dict[str, Any]] = {}
    for player, death in deaths_by_player.items():
        if death.get("killing_ability_id") != GROUP_SOAK_ABILITY_ID:
            continue
        best_wave = None
        best_gap = None
        for seq in soak_sequences:
            for wave in seq["waves"]:
                if not any(p["player"] == player for p in wave["soaked"]):
                    continue
                gap = abs(wave["timestamp_ms"] - death["timestamp_ms"])
                if best_gap is None or gap < best_gap:
                    best_gap = gap
                    best_wave = wave
        if best_wave is None:
            continue
        context[player] = {
            "wave_number": best_wave["wave_number"],
            "co_soakers": sorted(
                (p for p in best_wave["soaked"] if p["player"] != player),
                key=lambda p: p["player"],
            ),
        }
    return context


# Twin Fangs Mythic-only: each Rouse the Brood (Ithraz) spawns 10 Broodling of Ithraz adds, one
# per second, each begin-casting Visceral Burst until interrupted. A kick despawns the add;
# an unkicked one completes the cast (raid-wide damage, a separate ability id, carrying the
# add's own sourceInstance) and starts another. Confirmed across every ingested Mythic pull: no
# kicked Broodling ever cast again, and the order of first begincasts (not WCL's instance
# numbering, which is off by a swap here and there) is the spawn order.
ROUSE_THE_BROOD_ABILITY_ID = 1308356
VISCERAL_BURST_ABILITY_ID = 1308385
VISCERAL_BURST_DAMAGE_ABILITY_ID = 1308386
BROODLING_NAME = "Broodling of Ithraz"
# WCL's resourceActor: which side of the event its x/y belong to.
_RESOURCE_ACTOR_SOURCE = 1
_RESOURCE_ACTOR_TARGET = 2


def broodling_position_events(
    damage_events: list[dict[str, Any]],
    cast_events: list[dict[str, Any]],
    interrupts: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Trims one pull's Broodling-targeted DamageDone and Casts events (fetched with
    includeResources) down to what FightRawEvents.broodling_position_events stores: the first
    position-sampled hit on each Broodling instance, plus, for each Visceral Burst interrupt,
    the kicker's own cast at that same instance (its latest at or before the interrupt, since
    a travelling kick like Avenger's Shield lands a moment after it's cast).

    The kicker's cast is matched by source and target instance rather than ability id, since
    the interrupt event's ability id can differ from the cast's (Solar Beam's interrupt is
    97547, its cast 78675). All three lists must share one time base.
    """
    stored: list[dict[str, Any]] = []
    seen: set[tuple[Any, Any]] = set()
    for e in sorted(damage_events, key=lambda e: e["timestamp"]):
        key = (e.get("targetID"), e.get("targetInstance"))
        if (
            key in seen
            or "x" not in e
            or e.get("resourceActor") != _RESOURCE_ACTOR_TARGET
        ):
            continue
        seen.add(key)
        stored.append(
            {
                "timestamp": e["timestamp"],
                "type": "damage",
                "targetID": key[0],
                "targetInstance": key[1],
                "x": e["x"],
                "y": e["y"],
            }
        )

    positioned_casts = [
        e
        for e in cast_events
        if e.get("type") == "cast"
        and "x" in e
        and e.get("resourceActor") == _RESOURCE_ACTOR_SOURCE
    ]
    for interrupt in interrupts:
        if interrupt.get("extraAbilityGameID") != VISCERAL_BURST_ABILITY_ID:
            continue
        cast = max(
            (
                c
                for c in positioned_casts
                if c["timestamp"] <= interrupt["timestamp"]
                and c.get("sourceID") == interrupt.get("sourceID")
                and c.get("targetID") == interrupt.get("targetID")
                and c.get("targetInstance") == interrupt.get("targetInstance")
            ),
            key=lambda c: c["timestamp"],
            default=None,
        )
        if cast is None:
            continue
        stored.append(
            {
                "timestamp": cast["timestamp"],
                "type": "cast",
                "sourceID": cast["sourceID"],
                "abilityGameID": cast.get("abilityGameID"),
                "targetID": cast["targetID"],
                "targetInstance": cast["targetInstance"],
                "x": cast["x"],
                "y": cast["y"],
            }
        )
    return sorted(stored, key=lambda e: e["timestamp"])


# Every spot a Broodling can spawn at (raw WCL x, y), by zone. The bosses stand rooted in one of
# the triangular room's three corners (north for phase 1, then south-west or south-east, either
# way round), and each corner has the same fixed 10 spots, any of which can be reused within a
# wave: 2 between the bosses (front left/right, one each side of the midpoint), then 4 on each
# side running out from that side's boss, the front 2 of which the raid assigns to melee and the
# back 2 to ranged. The front spots belong to their side's melee too (BROODLING_ZONE_GROUPS).
# Left/right is from the raid's view, facing the bosses from the room's middle -- north in
# phase 1, south-east or south-west after. Confirmed across every ingested Mythic pull: all 502 position-sampled adds
# landed within ~1 yard of one of these, and a VOD check of phase 1 matched left to the west side.
# Rank, not distance, splits melee from ranged: the south-west corner's back spots sit ~28 yards
# out, where the other corners still have melee spots.
TWIN_FANGS_BROODLING_SPOTS: dict[str, tuple[tuple[int, int, str], ...]] = {
    "north": (
        (-608, 69235, "front_left"),
        (568, 69204, "front_right"),
        (-2628, 68403, "left_melee"),
        (-3054, 67686, "left_melee"),
        (-3240, 66221, "left_ranged"),
        (-3718, 65474, "left_ranged"),
        (2541, 68315, "right_melee"),
        (3008, 67596, "right_melee"),
        (3315, 66202, "right_ranged"),
        (3822, 65371, "right_ranged"),
    ),
    "south_west": (
        (-7312, 57339, "front_right"),
        (-6847, 56550, "front_left"),
        (-4881, 55675, "left_melee"),
        (-4100, 55711, "left_melee"),
        (-3245, 55634, "left_ranged"),
        (-2373, 55645, "left_ranged"),
        (-7210, 59551, "right_melee"),
        (-6771, 60306, "right_melee"),
        (-6387, 60956, "right_ranged"),
        (-5944, 61724, "right_ranged"),
    ),
    "south_east": (
        (7344, 57214, "front_left"),
        (6962, 56608, "front_right"),
        (7212, 59536, "left_melee"),
        (6661, 60478, "left_melee"),
        (6113, 61442, "left_ranged"),
        (5602, 62441, "left_ranged"),
        (5054, 55634, "right_melee"),
        (3892, 55573, "right_melee"),
        (2931, 55590, "right_ranged"),
        (1951, 55533, "right_ranged"),
    ),
}
BROODLING_ZONE_LABELS = {
    "front_left": "Front left melee",
    "left_melee": "Left melee",
    "left_ranged": "Left ranged",
    "front_right": "Front right melee",
    "right_melee": "Right melee",
    "right_ranged": "Right ranged",
}
# Which assignment each zone's adds count toward: the raid numbers a side's melee adds together
# whether they spawn at the front spot or the melee spots (front left, then two left melee, reads
# Front left melee #1, Left melee #2, Left melee #3).
BROODLING_ZONE_GROUPS = {
    "front_left": "left_melee",
    "left_melee": "left_melee",
    "left_ranged": "left_ranged",
    "front_right": "right_melee",
    "right_melee": "right_melee",
    "right_ranged": "right_ranged",
}
WCL_UNITS_PER_YARD = 100
# Interrupt tooltip range in yards, keyed by the interrupt event's own abilityGameID (not always
# the cast's -- see broodling_position_events), for every kick seen on a Broodling so far. An add
# kicked before anything damaged it has only its kicker's position to go on; it must have been
# within reach of that. A kick missing from here just leaves that add's zone unresolved.
#
# Reach runs well past tooltip range (Rebuke lands from up to 16 yards away): the margin was
# tuned against the 476 kicks in the ingested Mythic pulls whose add also had an exact position.
# At 12 yards the true spot's zone was in reach for all but one (a 47-yard Silence, which is
# also the one wrong answer among the 71 kicks narrowed to a single zone, so the Mechanics tab
# marks these "from kick range"); 10 yards dropped two true spots, 15 left most kicks ambiguous.
BROODLING_KICK_RANGE_YD = {
    31935: 30,  # Avenger's Shield
    2139: 40,  # Counterspell
    96231: 5,  # Rebuke
    351338: 25,  # Quell
    97547: 40,  # Solar Beam
    220543: 30,  # Silence
    147362: 40,  # Counter Shot
    6552: 5,  # Pummel
    1766: 5,  # Kick
    57994: 30,  # Wind Shear
    183752: 10,  # Disrupt
}
BROODLING_KICK_RANGE_MARGIN_YD = 12
# How far back from a death to look for the Visceral Burst hit that caused it.
BROODLING_DEATH_HIT_WINDOW_MS = 3_000
# Visceral Burst's cast time: every completed cast in the ingested Mythic pulls took 2.97-3.02s.
# An add still inside its first cast when the pull ended never gave anyone a real chance to kick
# it, so it's "pull_ended" rather than a missed kick.
VISCERAL_BURST_CAST_MS = 3_000


def _nearest_broodling_spot(x: float, y: float) -> tuple[str, str]:
    """(corner, zone) of the spawn spot nearest (x, y)."""
    return min(
        (
            (corner, zone, (sx - x) ** 2 + (sy - y) ** 2)
            for corner, spots in TWIN_FANGS_BROODLING_SPOTS.items()
            for sx, sy, zone in spots
        ),
        key=lambda s: s[2],
    )[:2]


def _broodling_kick_range_zones(
    cast: dict[str, Any], interrupt_ability_id: int, corner: str | None
) -> list[str]:
    """Zones of every spawn spot within kick reach of where the kicker stood, sorted. Limited to
    the wave's own corner when known: the room is small enough that a long kick from one corner
    also reaches another corner's spots, which aren't in use that wave."""
    range_yd = BROODLING_KICK_RANGE_YD.get(interrupt_ability_id)
    if range_yd is None:
        return []
    reach = (range_yd + BROODLING_KICK_RANGE_MARGIN_YD) * WCL_UNITS_PER_YARD
    corners = [corner] if corner else list(TWIN_FANGS_BROODLING_SPOTS)
    return sorted(
        {
            zone
            for c in corners
            for sx, sy, zone in TWIN_FANGS_BROODLING_SPOTS[c]
            if (sx - cast["x"]) ** 2 + (sy - cast["y"]) ** 2 <= reach**2
        }
    )


def _broodling_zones(
    key: tuple[Any, Any],
    exact: dict[tuple[Any, Any], dict[str, Any]],
    kick_casts: dict[tuple[Any, Any], dict[str, Any]],
    interrupt: dict[str, Any] | None,
    corner: str | None,
) -> tuple[list[str], str | None]:
    """(candidate zones, position source) for one Broodling: its exact spot's zone if any hit
    on it carried its position, else every zone in kick reach of its kicker, else nothing."""
    if key in exact:
        return [_nearest_broodling_spot(exact[key]["x"], exact[key]["y"])[1]], "exact"
    cast = kick_casts.get(key)
    if cast is not None and interrupt is not None:
        zones = _broodling_kick_range_zones(cast, interrupt["abilityGameID"], corner)
        if zones:
            return zones, "kick_range"
    return [], None


def _broodling_deaths_by_add(
    deaths: list[dict[str, Any]],
    damage_taken: list[dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
) -> dict[tuple[Any, Any], list[dict[str, Any]]]:
    """Every Visceral Burst death, keyed by the Broodling whose Burst landed the killing hit:
    the latest Burst hit on that player at or before their death."""
    hits = sorted(
        (
            e
            for e in damage_taken
            if e.get("abilityGameID") == VISCERAL_BURST_DAMAGE_ABILITY_ID
        ),
        key=lambda e: e["timestamp"],
    )
    killed: dict[tuple[Any, Any], list[dict[str, Any]]] = defaultdict(list)
    for death in deaths:
        if death.get("killingAbilityGameID") != VISCERAL_BURST_DAMAGE_ABILITY_ID:
            continue
        hit = max(
            (
                h
                for h in hits
                if h.get("targetID") == death.get("targetID")
                and 0
                <= death["timestamp"] - h["timestamp"]
                <= BROODLING_DEATH_HIT_WINDOW_MS
            ),
            key=lambda h: h["timestamp"],
            default=None,
        )
        actor = actor_lookup.get(death.get("targetID"))
        if hit is None or actor is None:
            continue
        killed[(hit.get("sourceID"), hit.get("sourceInstance"))].append(
            {"player": actor["name"], "class": actor["class"]}
        )
    return killed


def _broodling_kick_entry(
    interrupt: dict[str, Any] | None,
    begincasts: list[dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
) -> dict[str, Any] | None:
    if interrupt is None:
        return None
    started = max(
        (
            b["timestamp"]
            for b in begincasts
            if b["timestamp"] <= interrupt["timestamp"]
        ),
        default=interrupt["timestamp"],
    )
    actor = actor_lookup.get(interrupt.get("sourceID"), {})
    return {
        "player": actor.get("name"),
        "class": actor.get("class"),
        "ability_id": interrupt.get("abilityGameID"),
        "ability_name": interrupt.get("ability_name"),
        "ability_icon": interrupt.get("ability_icon"),
        "timestamp_ms": interrupt["timestamp"],
        "elapsed_ms": interrupt["timestamp"] - started,
        "remaining_ms": max(
            0, started + VISCERAL_BURST_CAST_MS - interrupt["timestamp"]
        ),
    }


def _number_broodling_adds(adds: list[dict[str, Any]]) -> None:
    """Numbers each add within its group (BROODLING_ZONE_GROUPS), in spawn order. An add whose
    group is unknown could have been in any of its candidates' groups (or anywhere, with no
    candidates), so every later add in one of those groups gets number_uncertain: its number
    may be one too low."""
    counts: Counter = Counter()
    maybe_shifted: set[str] = set()
    for add in adds:
        group = add["group"]
        if group is None:
            candidates = add["candidate_zones"] or BROODLING_ZONE_GROUPS
            maybe_shifted.update(BROODLING_ZONE_GROUPS[z] for z in candidates)
            add["zone_number"] = None
            add["number_uncertain"] = False
            continue
        counts[group] += 1
        add["zone_number"] = counts[group]
        add["number_uncertain"] = group in maybe_shifted


BroodlingKey = tuple[Any, Any]


@dataclass
class _BroodlingIndex:
    """One pull's Broodling-relevant events, each keyed by (actor id, instance)."""

    begincasts: dict[BroodlingKey, list[dict[str, Any]]]
    completed_casts: dict[BroodlingKey, list[dict[str, Any]]]
    kicks: dict[BroodlingKey, dict[str, Any]]
    exact: dict[BroodlingKey, dict[str, Any]]
    kick_casts: dict[BroodlingKey, dict[str, Any]]
    killed: dict[BroodlingKey, list[dict[str, Any]]]
    actor_lookup: dict[int, dict[str, Any]]
    fight_duration_ms: int | None
    player_deaths: list[dict[str, Any]]
    hit_times: dict[int, list[int]]


def _index_broodling_events(
    boss_casts: list[dict[str, Any]],
    interrupts: list[dict[str, Any]],
    position_events: list[dict[str, Any]],
    *,
    damage_taken: list[dict[str, Any]],
    deaths: list[dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    fight_duration_ms: int | None,
) -> _BroodlingIndex:
    begincasts: dict[BroodlingKey, list[dict[str, Any]]] = defaultdict(list)
    completed_casts: dict[BroodlingKey, list[dict[str, Any]]] = defaultdict(list)
    for e in sorted(boss_casts, key=lambda e: e["timestamp"]):
        if e.get("abilityGameID") != VISCERAL_BURST_ABILITY_ID:
            continue
        key = (e.get("sourceID"), e.get("sourceInstance"))
        if e.get("type") == "begincast":
            begincasts[key].append(e)
        elif e.get("type") == "cast":
            completed_casts[key].append(e)
    kicks: dict[BroodlingKey, dict[str, Any]] = {}
    for i in sorted(interrupts, key=lambda e: e["timestamp"]):
        if i.get("extraAbilityGameID") == VISCERAL_BURST_ABILITY_ID:
            kicks.setdefault((i.get("targetID"), i.get("targetInstance")), i)
    by_type: dict[str, dict[BroodlingKey, dict[str, Any]]] = defaultdict(dict)
    for e in position_events:
        by_type[e["type"]][(e["targetID"], e["targetInstance"])] = e
    hit_times: dict[int, list[int]] = defaultdict(list)
    for e in sorted(damage_taken, key=lambda e: e["timestamp"]):
        hit_times[e.get("targetID")].append(e["timestamp"])
    return _BroodlingIndex(
        begincasts=begincasts,
        completed_casts=completed_casts,
        kicks=kicks,
        exact=by_type["damage"],
        kick_casts=by_type["cast"],
        killed=_broodling_deaths_by_add(deaths, damage_taken, actor_lookup),
        actor_lookup=actor_lookup,
        fight_duration_ms=fight_duration_ms,
        player_deaths=sorted(
            (d for d in deaths if d.get("targetID") in actor_lookup),
            key=lambda d: d["timestamp"],
        ),
        hit_times=hit_times,
    )


def _broodling_wave_end(
    start: int, keys: list[BroodlingKey], index: _BroodlingIndex
) -> int:
    """When a wave's last add was dealt with: its latest kick, completed Burst, or cast still
    running (capped at the pull's end). An unkicked add keeps recasting, so this can run well
    past the last spawn."""
    times = [start]
    for key in keys:
        times += [e["timestamp"] for e in index.completed_casts[key]]
        times += [
            e["timestamp"] + VISCERAL_BURST_CAST_MS for e in index.begincasts[key]
        ]
        if key in index.kicks:
            times.append(index.kicks[key]["timestamp"])
    end = max(times)
    if index.fight_duration_ms is not None:
        end = min(end, index.fight_duration_ms)
    return end


def _broodling_dead_before(start: int, index: _BroodlingIndex) -> list[dict[str, Any]]:
    """Players dead when a wave began. Battle rezzes aren't logged, so a player whose last
    death before start is followed by any damage taken before start counts as rezzed."""
    last_death: dict[int, int] = {}
    for d in index.player_deaths:
        if d["timestamp"] <= start:
            last_death[d["targetID"]] = d["timestamp"]
    dead = []
    for target, died_at in last_death.items():
        hits = index.hit_times.get(target, [])
        i = bisect_right(hits, died_at)
        if i == len(hits) or hits[i] > start:
            actor = index.actor_lookup[target]
            dead.append({"player": actor["name"], "class": actor["class"]})
    return sorted(dead, key=lambda p: p["player"])


def _broodling_died_during(
    start: int, end: int, index: _BroodlingIndex
) -> list[dict[str, Any]]:
    """Every player death while a wave was live, in time order, with what killed them."""
    return [
        {
            "player": index.actor_lookup[d["targetID"]]["name"],
            "class": index.actor_lookup[d["targetID"]]["class"],
            "timestamp_ms": d["timestamp"],
            "ability_id": d.get("killingAbilityGameID"),
            "ability_name": d.get("killing_ability_name"),
            "ability_icon": d.get("killing_ability_icon"),
        }
        for d in index.player_deaths
        if start <= d["timestamp"] <= end
    ]


def _broodling_wave_corner(
    keys: list[BroodlingKey], index: _BroodlingIndex
) -> str | None:
    """The corner the bosses stood in for one wave: where most of its exactly-placed adds
    spawned. None if no add in the wave has an exact position."""
    corners = Counter(
        _nearest_broodling_spot(index.exact[k]["x"], index.exact[k]["y"])[0]
        for k in keys
        if k in index.exact
    )
    return corners.most_common(1)[0][0] if corners else None


def _broodling_phases(corners: list[str | None]) -> list[int]:
    """Each wave's phase: 1 to start, up one whenever the bosses' corner changes. A wave whose
    corner is unknown stays in the current phase."""
    phases = []
    phase = 1
    previous = None
    for corner in corners:
        if corner is not None:
            if previous is not None and corner != previous:
                phase += 1
            previous = corner
        phases.append(phase)
    return phases


def _broodling_kick_status(
    interrupt: dict[str, Any] | None,
    bursts: int,
    last_begincast_ms: int,
    index: _BroodlingIndex,
) -> str:
    """ "kicked", "missed", or "pull_ended" for an add that never got a Burst off because the
    pull ended partway through its first cast (see VISCERAL_BURST_CAST_MS)."""
    if interrupt is not None:
        return "kicked"
    cast_would_end = last_begincast_ms + VISCERAL_BURST_CAST_MS
    if (
        bursts == 0
        and index.fight_duration_ms is not None
        and cast_would_end > index.fight_duration_ms
    ):
        return "pull_ended"
    return "missed"


def _broodling_add(
    order: int, key: BroodlingKey, index: _BroodlingIndex, corner: str | None
) -> dict[str, Any]:
    """One Broodling's entry, minus zone_number/number_uncertain (see
    _number_broodling_adds). Bursts only count completed casts before any kick, so a kick
    landing on the same tick as a cast's completion isn't also counted as a Burst."""
    interrupt = index.kicks.get(key)
    zones, source = _broodling_zones(
        key, index.exact, index.kick_casts, interrupt, corner
    )
    kicked_at = interrupt["timestamp"] if interrupt else float("inf")
    bursts = sum(1 for e in index.completed_casts[key] if e["timestamp"] < kicked_at)
    groups = {BROODLING_ZONE_GROUPS[z] for z in zones}
    return {
        "spawn_order": order,
        "begincast_ms": index.begincasts[key][0]["timestamp"],
        "zone": zones[0] if len(zones) == 1 else None,
        "group": groups.pop() if len(groups) == 1 else None,
        "zone_label": " or ".join(BROODLING_ZONE_LABELS[z] for z in zones) or "Unknown",
        "candidate_zones": zones,
        "position_source": source,
        "kick": _broodling_kick_entry(
            interrupt, index.begincasts[key], index.actor_lookup
        ),
        "kick_status": _broodling_kick_status(
            interrupt, bursts, index.begincasts[key][-1]["timestamp"], index
        ),
        "bursts": bursts,
        "killed": index.killed.get(key, []),
    }


def twin_fangs_broodling_waves(
    boss_casts: list[dict[str, Any]],
    interrupts: list[dict[str, Any]],
    position_events: list[dict[str, Any]],
    *,
    damage_taken: list[dict[str, Any]],
    deaths: list[dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    fight_duration_ms: int | None,
) -> list[dict[str, Any]]:
    """Every Rouse the Brood wave on Mythic Twin Fangs: each Broodling in spawn order, which
    zone it spawned in (TWIN_FANGS_BROODLING_SPOTS) and its number within that zone's group
    (BROODLING_ZONE_GROUPS) this wave, who kicked it and how far into the cast, how many
    Visceral Bursts it got off, and who those killed. Empty for every other boss and difficulty.

    position_events is FightRawEvents.broodling_position_events; deaths and damage_taken are
    the raw WCL lists (deaths keyed by targetID/killingAbilityGameID). An add's zone comes from
    its own position when any hit on it carried one (position_source "exact"), else from the
    spots in reach of its kicker ("kick_range"), limited to the corner the wave's other adds
    spawned in. candidate_zones always lists every zone that leaves (empty when nothing's
    known); zone is set only when there's exactly one, group whenever they share one (a kick
    that can't tell Front left from Left melee still counts toward left melee).

    phase counts boss positions: 1 for the starting corner, going up each time a wave's adds
    spawn around a different corner than the wave before (a wave with no exactly-placed add
    can't tell, so it stays in the current phase). The encounter's own phase transitions
    aren't stored per pull, and the bosses moving is what changes the spots anyway.

    kick carries elapsed_ms (into the cast) and remaining_ms (left of VISCERAL_BURST_CAST_MS).

    kick_status is "kicked", "missed", or "pull_ended" for an unkicked add still inside its
    first cast when the pull ended at fight_duration_ms (a wipe mid-wave, not a missed kick; an
    add that already got a Burst off still counts as missed). kick is None unless kicked.

    dead_before lists players already dead at the Rouse the Brood cast (see
    _broodling_dead_before for battle rezzes); died_during every player death from then until
    the wave's last add was dealt with (_broodling_wave_end), whatever killed them.

    Returns [{wave, phase, timestamp_ms, kicked, missed, pull_ended, roster_size (every player
    in the pull, alive or not, for an "alive/total" count), dead_before, died_during,
    adds: [{spawn_order, begincast_ms, zone, group, zone_label, candidate_zones,
    position_source, zone_number, number_uncertain, kick_status, kick, bursts, killed}, ...]},
    ...], the three counts tallying kick_status. dead_before is [{player, class}];
    died_during is [{player, class, timestamp_ms, ability_id, ability_name, ability_icon}].
    """
    rouses = sorted(
        e["timestamp"]
        for e in boss_casts
        if e.get("abilityGameID") == ROUSE_THE_BROOD_ABILITY_ID
        and e.get("type") == "cast"
    )
    if not rouses:
        return []
    index = _index_broodling_events(
        boss_casts,
        interrupts,
        position_events,
        damage_taken=damage_taken,
        deaths=deaths,
        actor_lookup=actor_lookup,
        fight_duration_ms=fight_duration_ms,
    )
    first_begincast = {
        key: begincasts[0]["timestamp"] for key, begincasts in index.begincasts.items()
    }
    ends = [*rouses[1:], float("inf")]
    keys_by_wave = [
        sorted(
            (k for k, ts in first_begincast.items() if start <= ts < end),
            key=lambda k: first_begincast[k],
        )
        for start, end in zip(rouses, ends)
    ]
    corners = [_broodling_wave_corner(keys, index) for keys in keys_by_wave]
    waves = []
    for number, (start, keys, corner, phase) in enumerate(
        zip(rouses, keys_by_wave, corners, _broodling_phases(corners)), start=1
    ):
        adds = [
            _broodling_add(order, key, index, corner)
            for order, key in enumerate(keys, start=1)
        ]
        _number_broodling_adds(adds)
        statuses = Counter(a["kick_status"] for a in adds)
        waves.append(
            {
                "wave": number,
                "phase": phase,
                "timestamp_ms": start,
                "kicked": statuses["kicked"],
                "missed": statuses["missed"],
                "pull_ended": statuses["pull_ended"],
                "adds": adds,
                "roster_size": len(actor_lookup),
                "dead_before": _broodling_dead_before(start, index),
                "died_during": _broodling_died_during(
                    start, _broodling_wave_end(start, keys, index), index
                ),
            }
        )
    return waves


# Twin Fangs-specific: Eternal Venom (debuff ability id 1290336) stacks up from several
# distinct causes, only some of which are mistakes. Every stack-gain event (applydebuff/
# applydebuffstack) is matched against a nearby cause in priority order below; whatever's left
# unmatched is a "wave" hit -- the mechanic has no dedicated log signature of its own, so it's
# identified purely by elimination. Hardcoded rather than officer-configurable, same reasoning
# as Dawn Crystal/Ula'tek egg/Mephitic Thrash/Group Soak.
ETERNAL_VENOM_ABILITY_ID = 1290336
# Caustic Globule: soaking an orb gives one stack, expected. If it isn't soaked in time it
# explodes and stacks the whole (currently alive) raid at once instead -- a real mistake. The
# soak and the explosion are two distinct ability ids sharing the same "Caustic Globule" display
# name (same pattern as ETERNAL_VENOM_TICK_KILL_ABILITY_ID/ETERNAL_VENOM_STACK_CAP_KILL_ABILITY_ID
# and Twin Fangs' "Stir the Depths" damage-vs-debuff ids): confirmed against a real ingested pull
# (report WC9ncPAHavyfGq3Q, pull 16) where the explosion id hit 19 players within a 3ms span.
CAUSTIC_GLOBULE_ABILITY_ID = 1289201
CAUSTIC_GLOBULE_EXPLOSION_ABILITY_ID = 1290338
# Venomous Emergence: a snake add spawning hits and stacks everyone at once, always expected.
VENOMOUS_EMERGENCE_ABILITY_ID = 1308122
# Caustic Deluge: an orb landing as it spawns, hitting whoever's standing where it lands -- a
# mistake. Confirmed against report k6Pfz8KrbwCB3TFQ's 24 Mythic pulls: every one of its 112
# hits on a player gave a stack, 1-3 players at a time, about 2s before that orb wave's first
# soak. Before it was matched here, all of these fell through to the leftover "wave" bucket.
CAUSTIC_DELUGE_ABILITY_ID = 1289994
# Corrosive Spit: a Spawn of Vexhul add's frontal, expected only for the player it was actually
# cast at (FightRawEvents.corrosive_spit_casts) -- anyone else caught in the cone is a mistake.
CORROSIVE_SPIT_DAMAGE_ABILITY_ID = 1293295
# Vile Flood: an avoidable ground effect. Always a mistake to be hit by it -- checked directly
# against damage_taken rather than via stack matching, since a capped stack count means a hit
# doesn't always produce its own stack-gain event (confirmed against a live report: some Vile
# Flood hits have no nearby stack-gain event at all).
VILE_FLOOD_ABILITY_ID = 1294605
# WCL's hitType for a hit the target was immune to. A Death Knight's Anti-Magic Shell makes Vile
# Flood land as one of these: no damage and no stack (confirmed against report
# k6Pfz8KrbwCB3TFQ, 26 of 31 Death Knight Vile Flood hits), so it's a correctly-handled beam,
# not a fail.
WCL_HIT_TYPE_IMMUNE = 10
# Stir the Depths: the debuff a player carries while actively being pushed by a wave (damage id
# 1292806, debuff id below -- same "one display name, two ids" pattern as CAUSTIC_GLOBULE_ABILITY_ID/
# CAUSTIC_GLOBULE_EXPLOSION_ABILITY_ID). Used to confirm a leftover unmatched stack gain is really
# a wave hit rather than assuming it by elimination alone, and to detect "riding" a wave (staying
# in it through a second push without the debuff ever falling off -- confirmed real: a healer's
# Tranquility cast carried them through two pushes in one span) by checking for more than one
# stack gain inside the same apply/remove span. Confirmed against every ingested Twin Fangs pull
# (report 56 + report WC9ncPAHavyfGq3Q): 288 of 294 real spans had a matching Eternal Venom stack
# gain within ETERNAL_VENOM_MATCH_WINDOW_MS of the span; the remaining 6 are all a stack-cap kill
# (ETERNAL_VENOM_STACK_CAP_KILL_ABILITY_ID) landing at that same moment -- a stack-cap death's
# final stack is never logged as its own applydebuffstack (see that id's comment), so there's
# simply no leftover gain event left to match for those, not a detection gap.
STIR_THE_DEPTHS_DEBUFF_ABILITY_ID = 1292807
# How close (in ms) a stack-gain event has to be to a damage/cast event to be considered caused
# by it. Confirmed against a real ingested pull (fight 1359, "The Twin Fangs"): orb soak, snake
# AoE, and Corrosive Spit hits all land their matching debuff event within 0-1ms.
ETERNAL_VENOM_MATCH_WINDOW_MS = 100
# Two distinct killing_ability_ids hide behind the same "Eternal Venom" death cause: a death via
# the regular periodic tick (real raid damage stacking on top of whatever else is happening, can
# happen well below the stack cap) and a death via hitting the stack cap outright (an instant,
# HP-independent kill). The stack-cap id is never a real cast/damage event -- confirmed absent
# from every ingested pull's damage_ability_names/debuff_ability_names/death_only_ability_names
# caches, so it has no real Wowhead spell page and is treated as a pseudo-ability id in
# fight.html's ability_link, same as WCL's own auto-attack/fall-damage reserved ids. Confirmed
# against real ingested Heroic pulls (report 56): every stack-cap death has the debuff at its
# highest *logged* stack (one below the actual cap, since the capping stack-application and the
# death happen simultaneously -- WCL logs the debuff's removal instead of one more
# applydebuffstack) immediately followed by a removedebuff a few ms before death; tick deaths
# (e.g. Kíímo at 6 stacks, Frostituut at 8) show no such correlation.
ETERNAL_VENOM_TICK_KILL_ABILITY_ID = 1290480
ETERNAL_VENOM_STACK_CAP_KILL_ABILITY_ID = 1292348
# How long a Caustic Globule spawn wave (orbs cast in, then soaked or left to explode over the
# following several seconds) can run before the next hit belongs to a new wave. Confirmed
# against a real ingested pull (report 56, pull 20): soak hits within one wave land up to ~4.4s
# apart (the orbs are soaked one at a time, not all at once), while separate waves are 57-96s
# apart -- nowhere near ETERNAL_VENOM_MATCH_WINDOW_MS (100ms, for matching a single debuff-gain
# event to its immediate cause), which is far too tight for clustering a wave: confirmed it was
# splitting one real spawn into dozens of one-hit clusters, none of which ever grew past 2-3
# players, so an explosion that actually hit the whole raid over several seconds was never
# detected as one (every real ingested pull showed zero explosions until this was fixed).
ORB_WAVE_GAP_MS = 8_000
# Fewest soak hits a cluster needs to start a new spawn wave. On Mythic a dying player drops 3
# orbs of their own (same Caustic Globule ability), which get soaked as a small separate cluster
# and would otherwise read as an extra wave. Confirmed across every ingested Twin Fangs pull:
# real waves are 11-12 soaks on Heroic and 13-29 on Mythic (15 almost every time), while the
# death-orb clusters are 1-9, landing right after 1-9 deaths (6 after two deaths, 9 after a
# nine-player wipe). 7 is one more than two deaths' worth: three or more deaths close together
# is a wipe anyway, so a death-orb cluster that big showing as its own wave doesn't matter. The
# only real waves under this are first waves on pulls where most of the raid was already dead
# in the opening seconds, which have nothing useful to show as a wave either. Only the wave
# grouping drops these: their soaks still count in caustic_globule_soak_counts.
ORB_WAVE_MIN_SOAKS = 7


def _stir_the_depths_span(
    spans: list[tuple[int, int | None]], timestamp_ms: int
) -> tuple[int, int | None] | None:
    """The Stir the Depths apply/remove span (from build_debuff_intervals_by_id) covering
    timestamp_ms, padded by ETERNAL_VENOM_MATCH_WINDOW_MS on both ends for the same log-ordering
    slack every other match in this module allows. None if timestamp_ms falls in no span.
    """
    for start, end in spans:
        if start - ETERNAL_VENOM_MATCH_WINDOW_MS <= timestamp_ms and (
            end is None or timestamp_ms <= end + ETERNAL_VENOM_MATCH_WINDOW_MS
        ):
            return (start, end)
    return None


# Stack-gain causes eternal_venom_stack_causes attributes that are part of the fight rather than
# a mistake: eternal_venom_violations is everything else.
ETERNAL_VENOM_EXPECTED_KINDS = frozenset({"orb_soak", "snake_aoe", "targeted_frontal"})


def eternal_venom_violations(
    debuffs: list[dict[str, Any]],
    damage_taken: list[dict[str, Any]],
    corrosive_spit_casts: list[dict[str, Any]],
    deaths_by_player: dict[str, dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    roster: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every Eternal Venom stack gain that shouldn't have happened, for Twin Fangs: every
    eternal_venom_stack_causes entry whose kind isn't in ETERNAL_VENOM_EXPECTED_KINDS, i.e. kind
    one of "orb_exploded"/"orb_spawn"/"untargeted_frontal"/"beam_hit"/"wave"/"unknown". Empty
    for every other boss.
    """
    return [
        c
        for c in eternal_venom_stack_causes(
            debuffs, damage_taken, corrosive_spit_casts, actor_lookup
        )
        if c["kind"] not in ETERNAL_VENOM_EXPECTED_KINDS
    ]


def eternal_venom_stack_causes(
    debuffs: list[dict[str, Any]],
    damage_taken: list[dict[str, Any]],
    corrosive_spit_casts: list[dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every Eternal Venom stack gain on Twin Fangs attributed to its cause, expected or not.
    Empty for every other boss, since ETERNAL_VENOM_ABILITY_ID never appears elsewhere.

    Each stack-gain event (applydebuff or applydebuffstack) is matched, in priority order, to
    the nearest cause within ETERNAL_VENOM_MATCH_WINDOW_MS for the same player: a solo orb soak,
    an orb-explode cluster, a snake-spawn AoE tick, an orb landing on its spawn (Caustic
    Deluge), or a Corrosive Spit hit (split into correctly-targeted vs. not, using
    corrosive_spit_casts). Vile Flood hits are checked directly rather than via matching (see
    VILE_FLOOD_ABILITY_ID) and always included, except ones the player was immune to (see
    WCL_HIT_TYPE_IMMUNE). Whatever stack-gain events remain unmatched after all of that are
    "wave" hits if the player had an active Stir the Depths debuff span at the time (see
    STIR_THE_DEPTHS_DEBUFF_ABILITY_ID), otherwise "unknown". Returns one entry per player-hit:
    {player, class, kind, ability, ability_id, icon, timestamp_ms, gained, rode_wave (wave
    only)}, kind one of "orb_soak"/"snake_aoe"/"targeted_frontal"
    (ETERNAL_VENOM_EXPECTED_KINDS) or "orb_exploded"/"orb_spawn"/"untargeted_frontal"/
    "beam_hit"/"wave"/"unknown". gained is whether a stack-gain event was actually matched to
    the hit (timestamp_ms is then the gain's): an explosion, orb spawn or Vile Flood hit at the
    stack cap has none, and expected kinds are only ever included when gained.
    rode_wave is True for a "wave" hit that shares its Stir the Depths span with another stack
    gain -- i.e. the player stayed inside a wave through more than one push instead of moving
    out after the first.
    """
    stack_gains = sorted(
        (
            e
            for e in debuffs
            if e.get("abilityGameID") == ETERNAL_VENOM_ABILITY_ID
            and e.get("type") in ("applydebuff", "applydebuffstack")
        ),
        key=lambda e: e["timestamp"],
    )
    if not stack_gains and not any(
        e.get("abilityGameID")
        in (
            CAUSTIC_GLOBULE_ABILITY_ID,
            CAUSTIC_GLOBULE_EXPLOSION_ABILITY_ID,
            VENOMOUS_EMERGENCE_ABILITY_ID,
            CAUSTIC_DELUGE_ABILITY_ID,
            CORROSIVE_SPIT_DAMAGE_ABILITY_ID,
            VILE_FLOOD_ABILITY_ID,
        )
        for e in damage_taken
    ):
        return []

    unmatched_by_target: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for gain in stack_gains:
        unmatched_by_target[gain["targetID"]].append(gain)

    def consume(target_id: int, timestamp_ms: int) -> dict[str, Any] | None:
        pool = unmatched_by_target.get(target_id)
        if not pool:
            return None
        candidate = min(pool, key=lambda e: abs(e["timestamp"] - timestamp_ms))
        if abs(candidate["timestamp"] - timestamp_ms) > ETERNAL_VENOM_MATCH_WINDOW_MS:
            return None
        pool.remove(candidate)
        return candidate

    def entry(
        kind: str, actor: dict[str, Any], cause: dict[str, Any], gain: dict | None
    ):
        return {
            "player": actor["name"],
            "class": actor.get("class"),
            "kind": kind,
            "ability": cause.get("ability_name"),
            "ability_id": cause.get("abilityGameID"),
            "icon": cause.get("ability_icon"),
            "timestamp_ms": gain["timestamp"] if gain else cause["timestamp"],
            "gained": gain is not None,
        }

    causes: list[dict[str, Any]] = []

    def add_expected(kind: str, hit: dict[str, Any], gain: dict | None) -> None:
        actor = actor_lookup.get(hit["targetID"])
        if gain and actor:
            causes.append(entry(kind, actor, hit, gain))

    # Orb soaks: a deliberate soak (CAUSTIC_GLOBULE_ABILITY_ID) is always expected, just consume
    # the matching stack-gain event. An unsoaked orb going off (CAUSTIC_GLOBULE_EXPLOSION_
    # ABILITY_ID -- a distinct ability id from the soak, confirmed against a real ingested pull:
    # report WC9ncPAHavyfGq3Q pull 16, 19 players hit within a 3ms span) always flags, for every
    # player it hits -- no clustering or "hit everyone alive" check needed, since the ability id
    # itself already distinguishes a soak from an explosion.
    for hit in damage_taken:
        if hit.get("abilityGameID") == CAUSTIC_GLOBULE_ABILITY_ID:
            add_expected("orb_soak", hit, consume(hit["targetID"], hit["timestamp"]))
    for hit in damage_taken:
        if hit.get("abilityGameID") != CAUSTIC_GLOBULE_EXPLOSION_ABILITY_ID:
            continue
        gain = consume(hit["targetID"], hit["timestamp"])
        actor = actor_lookup.get(hit["targetID"])
        if actor:
            causes.append(entry("orb_exploded", actor, hit, gain))

    # Snake-spawn AoE: always expected, just consume the matching stack-gain event.
    for hit in damage_taken:
        if hit.get("abilityGameID") == VENOMOUS_EMERGENCE_ABILITY_ID:
            add_expected("snake_aoe", hit, consume(hit["targetID"], hit["timestamp"]))

    # Orb landing on its spawn: always a mistake, for every player it hits.
    for hit in damage_taken:
        if hit.get("abilityGameID") != CAUSTIC_DELUGE_ABILITY_ID:
            continue
        gain = consume(hit["targetID"], hit["timestamp"])
        actor = actor_lookup.get(hit["targetID"])
        if actor:
            causes.append(entry("orb_spawn", actor, hit, gain))

    # Corrosive Spit: expected only if a same-(sourceID, sourceInstance) cast event actually
    # targeted this player.
    casts_by_instance: dict[tuple[Any, Any], list[dict[str, Any]]] = defaultdict(list)
    for cast in corrosive_spit_casts:
        if cast.get("type") == "cast":
            casts_by_instance[
                (cast.get("sourceID"), cast.get("sourceInstance"))
            ].append(cast)
    for hit in damage_taken:
        if hit.get("abilityGameID") != CORROSIVE_SPIT_DAMAGE_ABILITY_ID:
            continue
        candidates = casts_by_instance.get(
            (hit.get("sourceID"), hit.get("sourceInstance")), []
        )
        nearest = (
            min(candidates, key=lambda c: abs(c["timestamp"] - hit["timestamp"]))
            if candidates
            else None
        )
        gain = consume(hit["targetID"], hit["timestamp"])
        if nearest is not None and nearest["targetID"] == hit["targetID"]:
            add_expected("targeted_frontal", hit, gain)
            continue
        actor = actor_lookup.get(hit["targetID"])
        if actor:
            causes.append(entry("untargeted_frontal", actor, hit, gain))

    # Vile Flood: always a mistake unless the player was immune, checked directly rather than
    # via stack matching (a capped stack count means not every hit produces its own stack-gain
    # event).
    for hit in damage_taken:
        if (
            hit.get("abilityGameID") != VILE_FLOOD_ABILITY_ID
            or hit.get("hitType") == WCL_HIT_TYPE_IMMUNE
        ):
            continue
        gain = consume(hit["targetID"], hit["timestamp"])
        actor = actor_lookup.get(hit["targetID"])
        if actor:
            causes.append(entry("beam_hit", actor, hit, gain))

    # Whatever's left over is a wave hit if it landed inside a Stir the Depths span (see
    # STIR_THE_DEPTHS_DEBUFF_ABILITY_ID's comment), otherwise an unknown cause rather than a wave
    # assumed by elimination. rode_wave flags a stack gain that shares its span with another
    # one, i.e. more than one stack came from a single continuous push.
    stir_intervals = build_debuff_intervals_by_id(debuffs)
    for target_id, pool in unmatched_by_target.items():
        actor = actor_lookup.get(target_id)
        if not actor:
            continue
        spans = stir_intervals.get((target_id, STIR_THE_DEPTHS_DEBUFF_ABILITY_ID), [])
        matched_spans = [
            _stir_the_depths_span(spans, gain["timestamp"]) for gain in pool
        ]
        span_counts = Counter(s for s in matched_spans if s is not None)
        for gain, span in zip(pool, matched_spans):
            if span is None:
                causes.append(entry("unknown", actor, gain, gain))
                continue
            v = entry("wave", actor, gain, gain)
            v["rode_wave"] = span_counts[span] > 1
            causes.append(v)

    causes.sort(key=lambda v: v["timestamp_ms"])
    return causes


def _eternal_venom_stack_count_before(
    debuffs: list[dict[str, Any]], target_id: int, before_ms: int
) -> int:
    """target_id's Eternal Venom stack count from events strictly before before_ms -- i.e. what
    they were carrying going into a hit at before_ms, not counting any stack that hit itself
    causes. Same transition rules as the running counters elsewhere in this module.
    """
    stack = 0
    events = sorted(
        (
            e
            for e in debuffs
            if e.get("abilityGameID") == ETERNAL_VENOM_ABILITY_ID
            and e.get("targetID") == target_id
            and e["timestamp"] < before_ms
        ),
        key=lambda e: e["timestamp"],
    )
    for e in events:
        if e["type"] == "applydebuff":
            stack = 1
        elif e["type"] == "applydebuffstack":
            stack += 1
        elif e["type"] == "removedebuffstack":
            stack = max(0, stack - 1)
        elif e["type"] == "removedebuff":
            stack = 0
    return stack


def caustic_globule_soak_waves(
    damage_taken: list[dict[str, Any]],
    debuffs: list[dict[str, Any]],
    deaths_by_player: dict[str, dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    roster: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every Caustic Globule (orb) spawn wave on Twin Fangs, with a per-player soak count and
    starting Eternal Venom stack count for each: some players solo-soak more than one orb back
    to back within the same wave, which is the thing this is for -- a quick "who soaked how
    many, and how many stacks were they already carrying" read per wave, distinct from
    eternal_venom_violations' mistake-only view (an exploded wave still shows up here with
    whatever partial soaking happened before it went off).

    Hits are clustered into waves within ORB_WAVE_GAP_MS of the previous hit in the same
    cluster: a spawn wave plays out over several seconds as orbs are soaked one at a time, not
    all in an instant, so this needs a much wider window than the debuff-gain matching in
    eternal_venom_violations. A cluster with fewer than ORB_WAVE_MIN_SOAKS hits is death-dropped
    orbs, not a spawn wave (see that constant), so it's left out of the waves entirely. Those
    orbs are still soaked like any other, so per-player soak totals come from
    caustic_globule_soak_counts (every hit) instead of summing these waves. Returns one entry
    per wave, sorted by time: {number, timestamp_ms, end_ms, soaks: [{player, class, count,
    stacks_before}, ...], not_soaked: [{player, class, stacks_before}, ...], dead: [{player,
    class}, ...]}. number is the 1-based wave number within the pull, matching the real spawn
    count; end_ms is the wave's last soak hit. soaks sorted by count descending then player
    name.
    stacks_before is the stack count from _eternal_venom_stack_count_before at the player's
    *first* hit in the wave (not each individual hit), since that's "what they walked into this
    wave with" -- the thing worth flagging if it's already high. not_soaked/dead splits everyone
    who didn't soak the same way group_soak_sequences does: dead (already dead before the wave's
    first hit, so not soaking isn't a miss, and has no meaningful stack count to show) is kept
    separate from not_soaked (alive and simply didn't soak). not_soaked is sorted by
    stacks_before ascending then player name, not by count/name like soaks: the point of this
    list is spotting who *could* have soaked instead (lowest stacks first), not a scan order.
    """
    hits = sorted(
        (
            e
            for e in damage_taken
            if e.get("abilityGameID") == CAUSTIC_GLOBULE_ABILITY_ID
        ),
        key=lambda e: e["timestamp"],
    )
    if not hits:
        return []

    clusters: list[list[dict[str, Any]]] = []
    for hit in hits:
        if (
            clusters
            and hit["timestamp"] - clusters[-1][-1]["timestamp"] <= ORB_WAVE_GAP_MS
        ):
            clusters[-1].append(hit)
        else:
            clusters.append([hit])
    wave_clusters = [c for c in clusters if len(c) >= ORB_WAVE_MIN_SOAKS]

    waves = []
    for number, cluster in enumerate(wave_clusters, start=1):
        counts: dict[str, dict[str, Any]] = {}
        for hit in cluster:
            actor = actor_lookup.get(hit["targetID"])
            if not actor:
                continue
            entry = counts.setdefault(
                actor["name"],
                {
                    "player": actor["name"],
                    "class": actor.get("class"),
                    "count": 0,
                    "stacks_before": _eternal_venom_stack_count_before(
                        debuffs, hit["targetID"], hit["timestamp"]
                    ),
                },
            )
            entry["count"] += 1
        soaks = sorted(counts.values(), key=lambda s: (-s["count"], s["player"]))
        wave_start = cluster[0]["timestamp"]
        not_soaked = sorted(
            (
                {
                    "player": r["name"],
                    "class": r["class"],
                    "stacks_before": _eternal_venom_stack_count_before(
                        debuffs, r["id"], wave_start
                    ),
                }
                for r in roster
                if r["name"] not in counts
                and not (
                    r["name"] in deaths_by_player
                    and deaths_by_player[r["name"]]["timestamp_ms"] <= wave_start
                )
            ),
            key=lambda p: (p["stacks_before"], p["player"]),
        )
        dead = sorted(
            (
                {"player": r["name"], "class": r["class"]}
                for r in roster
                if r["name"] not in counts
                and r["name"] in deaths_by_player
                and deaths_by_player[r["name"]]["timestamp_ms"] <= wave_start
            ),
            key=lambda p: p["player"],
        )
        waves.append(
            {
                "number": number,
                "timestamp_ms": wave_start,
                "end_ms": cluster[-1]["timestamp"],
                "soaks": soaks,
                "not_soaked": not_soaked,
                "dead": dead,
            }
        )
    return waves


def caustic_globule_soak_counts(
    damage_taken: list[dict[str, Any]], actor_lookup: dict[int, dict[str, Any]]
) -> dict[str, int]:
    """Every Caustic Globule orb each player soaked all pull, by player name: spawn-wave orbs
    and death-dropped orbs alike, since both have to be soaked. Unlike
    caustic_globule_soak_waves, which leaves death-orb clusters out of its wave grouping, this
    is the source for every per-player soak total.
    """
    counts: dict[str, int] = defaultdict(int)
    for e in damage_taken:
        if e.get("abilityGameID") != CAUSTIC_GLOBULE_ABILITY_ID:
            continue
        actor = actor_lookup.get(e["targetID"])
        if actor:
            counts[actor["name"]] += 1
    return dict(counts)


def caustic_globule_set_stack_histories(
    soak_waves: list[dict[str, Any]],
    debuffs: list[dict[str, Any]],
    stack_causes: list[dict[str, Any]],
    roster: list[dict[str, Any]],
    soak_sequences: list[dict[str, Any]],
) -> dict[int, dict[str, dict[str, Any]]]:
    """Every player's Eternal Venom stack history at the end of each orb set, checked against
    Mythic Twin Fangs' per-set stack budget: nobody should come out of orb set N carrying more
    than N + 1 stacks. Covers every player alive for the set (a caustic_globule_soak_waves
    wave's soaks + not_soaked), with their stack count at the set's end (end_ms, plus
    ETERNAL_VENOM_MATCH_WINDOW_MS so the last soak's own stack lands).

    Start count + orbs soaked isn't enough to get there: stacks also come from snake spawns,
    add lines, beams and waves, including in the middle of a set, and each Group Soak takes one
    stack off. So this replays the player's whole Eternal Venom history up to the set's end,
    labelling each gain with its stack_causes (eternal_venom_stack_causes) kind -- "unknown" if
    none matched -- and each removedebuffstack as "group_soak". removedebuff resets the count to
    0: from exactly 1 stack it's also "group_soak" (a Group Soak taking the last stack logs as
    removedebuff, not removedebuffstack -- confirmed across every ingested Mythic pull, 99 of 154
    such removals had a Group Soak hit on that player within 300ms and the rest were deaths,
    which never matter here since a dead player's count at the set's end is 0), otherwise
    "cleared" (a death).

    A Group Soak the player was alive for but got hit by none of its three waves (a
    group_soak_sequences `missed_entirely` entry, from soak_sequences) is also listed, as a
    "missed_group_soak" event with delta 0 at that occurrence's first wave: it's the stack they
    should have had taken off, so it counts as a fail in the timeline even though the count
    itself doesn't move.

    Returns {wave number: {player name: {stacks, cap, over_cap, events: [{timestamp_ms, kind,
    ability, ability_id, icon, rode_wave, delta, stacks}, ...]}}}. over_cap is stacks > cap.
    delta is +1/-1 (or the drop to 0 for "cleared", or 0 for "missed_group_soak"), stacks the
    running count after the event.
    """
    cause_by_gain = {
        (c["player"], c["timestamp_ms"]): c for c in stack_causes if c["gained"]
    }
    history_by_id: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for e in sorted(debuffs, key=lambda e: e["timestamp"]):
        if e.get("abilityGameID") == ETERNAL_VENOM_ABILITY_ID:
            history_by_id[e["targetID"]].append(e)
    missed_soaks_by_player: dict[str, list[int]] = defaultdict(list)
    for sequence in soak_sequences:
        for p in sequence["missed_entirely"]:
            missed_soaks_by_player[p["player"]].append(sequence["start_timestamp_ms"])

    histories: dict[int, dict[str, dict[str, Any]]] = {}
    for wave in soak_waves:
        cap = wave["number"] + 1
        set_end = wave["end_ms"] + ETERNAL_VENOM_MATCH_WINDOW_MS
        alive = {s["player"] for s in wave["soaks"]} | {
            p["player"] for p in wave["not_soaked"]
        }
        by_player = {}
        for r in roster:
            if r["name"] not in alive:
                continue
            history = [e for e in history_by_id[r["id"]] if e["timestamp"] <= set_end]
            events = _eternal_venom_stack_events(history, r["name"], cause_by_gain)
            stacks = events[-1]["stacks"] if events else 0
            events = _with_missed_group_soaks(
                events,
                [t for t in missed_soaks_by_player[r["name"]] if t <= set_end],
            )
            by_player[r["name"]] = {
                "stacks": stacks,
                "cap": cap,
                "over_cap": stacks > cap,
                "events": events,
            }
        histories[wave["number"]] = by_player
    return histories


def _with_missed_group_soaks(
    events: list[dict[str, Any]], missed_at: list[int]
) -> list[dict[str, Any]]:
    """events with a delta-0 "missed_group_soak" entry merged in at each of missed_at, carrying
    the running stack count at that moment (see caustic_globule_set_stack_histories).
    """
    merged = list(events)
    for timestamp_ms in missed_at:
        stacks = next(
            (
                e["stacks"]
                for e in reversed(events)
                if e["timestamp_ms"] <= timestamp_ms
            ),
            0,
        )
        merged.append(
            {
                "timestamp_ms": timestamp_ms,
                "kind": "missed_group_soak",
                "ability": None,
                "ability_id": None,
                "icon": None,
                "rode_wave": False,
                "delta": 0,
                "stacks": stacks,
            }
        )
    return sorted(merged, key=lambda e: e["timestamp_ms"])


def _eternal_venom_stack_events(
    history: list[dict[str, Any]],
    player: str,
    cause_by_gain: dict[tuple[str, int], dict[str, Any]],
) -> list[dict[str, Any]]:
    """player's time-sorted Eternal Venom debuff events replayed into
    caustic_globule_set_stack_histories' labelled {timestamp_ms, kind, ability, ability_id, icon,
    rode_wave, delta, stacks} entries, with the same stack transition rules as _eternal_venom_stack_count_before.
    """
    stack = 0
    events = []
    for e in history:
        cause: dict[str, Any] = {}
        if e["type"] in ("applydebuff", "applydebuffstack"):
            cause = cause_by_gain.get((player, e["timestamp"]), {})
            kind = cause.get("kind", "unknown")
            new_stack = 1 if e["type"] == "applydebuff" else stack + 1
        elif e["type"] == "removedebuffstack":
            kind, new_stack = "group_soak", max(0, stack - 1)
        elif e["type"] == "removedebuff":
            # A Group Soak taking the last stack logs as removedebuff, not removedebuffstack.
            kind, new_stack = ("group_soak" if stack == 1 else "cleared"), 0
        else:
            continue
        events.append(
            {
                "timestamp_ms": e["timestamp"],
                "kind": kind,
                "ability": cause.get("ability"),
                "ability_id": cause.get("ability_id"),
                "icon": cause.get("icon"),
                "rode_wave": cause.get("rode_wave", False),
                "delta": new_stack - stack,
                "stacks": new_stack,
            }
        )
        stack = new_stack
    return events


def eternal_venom_orb_explosions(
    violations: list[dict[str, Any]],
    debuffs: list[dict[str, Any]],
    name_to_id: dict[str, int],
) -> list[dict[str, Any]]:
    """Every orb-explosion occurrence from eternal_venom_violations' output, collapsed back into
    one entry per explosion rather than one per player it hit: an explosion hits every
    currently-alive raider at once (see CAUSTIC_GLOBULE_ABILITY_ID's comment), a raid-wide
    failure to soak an orb in time, not any one player's individual mistake -- kept separate
    from eternal_venom_violations' per-player fails count for that reason.

    Entries are grouped within ETERNAL_VENOM_MATCH_WINDOW_MS of each other: each violation's
    timestamp_ms is that player's own debuff-gain event, which can differ by a few ms from the
    explosion's actual hit instant and from other affected players' own gain events. Returns
    [{timestamp_ms, players: [{player, class, stacks_before}, ...]}, ...] sorted by time.
    stacks_before is each player's Eternal Venom stack count going into the explosion, from
    _eternal_venom_stack_count_before at their own violation timestamp -- strictly before,
    so it excludes the stack the explosion itself just added. players sorted by stacks_before
    ascending then name, the same "who could least afford this" ordering as
    caustic_globule_soak_waves' not_soaked list.
    """
    exploded = sorted(
        (v for v in violations if v["kind"] == "orb_exploded"),
        key=lambda v: v["timestamp_ms"],
    )
    occurrences: list[list[dict[str, Any]]] = []
    for v in exploded:
        if (
            occurrences
            and v["timestamp_ms"] - occurrences[-1][-1]["timestamp_ms"]
            <= ETERNAL_VENOM_MATCH_WINDOW_MS
        ):
            occurrences[-1].append(v)
        else:
            occurrences.append([v])
    return [
        {
            "timestamp_ms": occurrence[0]["timestamp_ms"],
            "players": sorted(
                (
                    {
                        "player": v["player"],
                        "class": v["class"],
                        "stacks_before": _eternal_venom_stack_count_before(
                            debuffs, name_to_id[v["player"]], v["timestamp_ms"]
                        ),
                    }
                    for v in occurrence
                    if v["player"] in name_to_id
                ),
                key=lambda p: (p["stacks_before"], p["player"]),
            ),
        }
        for occurrence in occurrences
    ]


def eternal_venom_stack_cap_deaths_context(
    deaths: list[dict[str, Any]],
    violations: list[dict[str, Any]],
    group_soak_sequences: list[dict[str, Any]],
) -> dict[int, dict[str, Any]]:
    """For every Twin Fangs death actually caused by hitting the Eternal Venom stack cap
    (killing_ability_id == ETERNAL_VENOM_STACK_CAP_KILL_ABILITY_ID), how the player got there --
    the "how did they get to the cap" context shown wherever a death is shown (Summary/Details),
    alongside group_soak_death_note's equivalent for Group Soak deaths.

    Scoped to since that player's *previous* death this pull (or the pull start, if this is
    their first): Eternal Venom stacks reset to 0 on death (confirmed by the debuff's
    removedebuff event on every death in build_debuff_intervals_by_id), so anything before a
    prior death didn't contribute to this one. A player can die to the stack cap more than once
    in one pull via battle rez, and each such death gets its own independently-scoped count.

    fails_by_kind is a Counter of eternal_venom_violations entries for that player in the
    window, excluding "orb_exploded" -- same "raid-wide miss, not an individual one" exclusion
    venom_violations_by_player applies in web/routers/logs.py, and the same per-kind breakdown
    it shows (kind one of "wave"/"orb_spawn"/"untargeted_frontal"/"beam_hit"/"unknown"), so the
    death note can read
    e.g. "5 waves, 1 untargeted add line" instead of a single opaque total. orb_explosions
    counts the excluded "orb_exploded" entries separately: each one is still a stack that landed
    on this player on the way to the cap, just not their own individual mistake (an unsoaked orb
    hits everyone alive), so it's worth surfacing as its own count rather than folded into
    fails_by_kind or dropped. missed_soaks is unrelated to orb soaking -- it's Group Soak (WCL's
    real ability name "Ravenous Feast", officer-relabeled "Group soak" via AbilityDisplayName,
    see GROUP_SOAK_ABILITY_ID's comment) assignment misses: group_soak_sequences occurrences in
    the window where the player appears in that occurrence's missed_entirely list.

    Returns {death.timestamp_ms: {"player": str, "class": str, "fails_by_kind": Counter,
    "orb_explosions": int, "missed_soaks": int}}, one entry per stack-cap death -- timestamp_ms
    is unique per death since only one player can die at a given instant. player/class are
    carried on each entry (not just the dict key) so a caller aggregating across many pulls
    (e.g. web/routers/logs.py's report-level boss summary) can group by player without a
    separate deaths lookup.
    """
    deaths_sorted = sorted(deaths, key=lambda d: d["timestamp_ms"])
    last_death_ts_by_player: dict[str, int] = {}
    context: dict[int, dict[str, Any]] = {}
    for death in deaths_sorted:
        player = death["player"]
        window_start = last_death_ts_by_player.get(player, 0)
        window_end = death["timestamp_ms"]
        if death.get("killing_ability_id") == ETERNAL_VENOM_STACK_CAP_KILL_ABILITY_ID:
            player_violations = [
                v
                for v in violations
                if v["player"] == player
                and window_start <= v["timestamp_ms"] <= window_end
            ]
            fails_by_kind = Counter(
                v["kind"] for v in player_violations if v["kind"] != "orb_exploded"
            )
            orb_explosions = sum(
                1 for v in player_violations if v["kind"] == "orb_exploded"
            )
            missed_soaks = sum(
                1
                for seq in group_soak_sequences
                if window_start <= seq["start_timestamp_ms"] <= window_end
                and any(p["player"] == player for p in seq["missed_entirely"])
            )
            context[window_end] = {
                "player": player,
                "class": death.get("class"),
                "fails_by_kind": fails_by_kind,
                "orb_explosions": orb_explosions,
                "missed_soaks": missed_soaks,
            }
        last_death_ts_by_player[player] = window_end
    return context


# The Coiled Altar-specific: Mind Control (debuff ability id 1297445) briefly makes a player
# hostile and can walk/jump them off the platform's edge. A death from that fall carries no
# real killing ability -- WCL logs either "Fall damage" (its reserved pseudo id 3, see
# fight.html's reserved_pseudo_ability_ids) or nothing at all (no killingAbilityGameID, shown as
# "Unknown Ability") -- indistinguishable from a genuinely unexplained death unless the player
# was actually under Mind Control's effect when they died. COILED_ALTAR_MIND_CONTROL_FALL_WINDOW_MS
# allows the debuff to have fallen off up to a few seconds before the death, since a player
# broken out of Mind Control mid-air keeps falling to their death anyway. Confirmed against
# every ingested Heroic pull (report 1zwWVX7jQTPbv9gf): the death-to-debuff-end gap for a real
# MC fall is bimodal, either near-instant (under 25ms, the debuff and death landing in the same
# log tick) or 2.8-6.8s (control returned before the player hit the ground) -- checked against
# the VODs for the three largest gaps (Acedyas/Danii on pull 12, Kíímo on pull 14, all confirmed
# genuine), and the next-nearest unrelated MC use before a death was 16s+ away, so 7.5s clears
# every real case with margin while staying well short of that noise floor.
COILED_ALTAR_MIND_CONTROL_ABILITY_ID = 1297445
COILED_ALTAR_MIND_CONTROL_FALL_WINDOW_MS = 7_500


def coiled_altar_mind_control_deaths(
    deaths: list[dict[str, Any]],
    debuffs: list[dict[str, Any]],
    name_to_id: dict[str, int],
) -> set[int]:
    """timestamp_ms of every Coiled Altar death actually caused by Mind Control walking/jumping
    the player off the platform's edge, rather than a genuinely unexplained death: a death with
    no real killing ability (Fall damage's pseudo id 3, or no killingAbilityGameID at all) where
    Mind Control (COILED_ALTAR_MIND_CONTROL_ABILITY_ID) was active on that player, or had fallen
    off no more than COILED_ALTAR_MIND_CONTROL_FALL_WINDOW_MS earlier. Relabeled wherever the
    death is shown (fight.html's death_label). Empty for every boss but The Coiled Altar, since
    that debuff id never appears elsewhere.
    """
    intervals = build_debuff_intervals_by_id(debuffs)
    flagged: set[int] = set()
    for death in deaths:
        if death.get("killing_ability_id") not in (None, 3):
            continue
        target_id = name_to_id.get(death["player"])
        if target_id is None:
            continue
        ts = death["timestamp_ms"]
        spans = intervals.get((target_id, COILED_ALTAR_MIND_CONTROL_ABILITY_ID), [])
        if any(
            start <= ts
            and (end is None or ts - end <= COILED_ALTAR_MIND_CONTROL_FALL_WINDOW_MS)
            for start, end in spans
        ):
            flagged.add(ts)
    return flagged


# The Coiled Altar-specific: Hex Lord Malacrass casts Deathguard (ability id 1304028) once each
# time a boss segment's health pool resets to 100% for the next phase, and it knocks the raid
# back -- anyone knocked off the platform's edge dies the same way a Mind Control fall does (no
# real killing ability logged, see coiled_altar_mind_control_deaths' docstring). Confirmed
# against every ingested Heroic pull with a Deathguard cast (report 1zwWVX7jQTPbv9gf): every
# real-ability-less death shortly after one landed within 4.2-5.6s of the cast, while the pulls
# where nobody died to the knockback had their next real-ability-less death 100s+ later --
# COILED_ALTAR_DEATHGUARD_KNOCKBACK_WINDOW_MS clears the confirmed cases with margin while
# staying well short of that gap.
COILED_ALTAR_DEATHGUARD_ABILITY_ID = 1304028
COILED_ALTAR_DEATHGUARD_KNOCKBACK_WINDOW_MS = 8_000


def coiled_altar_deathguard_deaths(
    deaths: list[dict[str, Any]],
    boss_casts: list[dict[str, Any]],
) -> set[int]:
    """timestamp_ms of every Coiled Altar death actually caused by Deathguard's knockback,
    rather than a genuinely unexplained death: a death with no real killing ability (Fall
    damage's pseudo id 3, or no killingAbilityGameID at all) within
    COILED_ALTAR_DEATHGUARD_KNOCKBACK_WINDOW_MS of a Deathguard cast. Relabeled wherever the
    death is shown (fight.html's death_label). Empty for every boss but The Coiled Altar, since
    that ability id never appears elsewhere.
    """
    cast_timestamps = sorted(
        e["timestamp"]
        for e in boss_casts
        if e.get("abilityGameID") == COILED_ALTAR_DEATHGUARD_ABILITY_ID
        and e.get("type") == "cast"
    )
    flagged: set[int] = set()
    for death in deaths:
        if death.get("killing_ability_id") not in (None, 3):
            continue
        ts = death["timestamp_ms"]
        if any(
            0 <= ts - cast_ts <= COILED_ALTAR_DEATHGUARD_KNOCKBACK_WINDOW_MS
            for cast_ts in cast_timestamps
        ):
            flagged.add(ts)
    return flagged


# The Coiled Altar-specific: Gravebound (debuff id 1286837) marks a targeted player with a
# detonating circle; anyone caught in the blast, including the marked player themselves, spawns
# 3 ghosts that must be picked up to clear a stack each. Whatever stacks are still uncollected
# when the debuff's own duration runs out deal a penalty hit -- 1297906 in the common case,
# 1308330 in a rarer, apparently smaller-magnitude case (the two were never confirmed as distinct
# thresholds, just that both only ever fire at/right after Gravebound falls off). Also hits
# anyone standing too close to someone else's explosion, so a death to either id doesn't
# necessarily mean the dead player's own ghosts went uncollected.
COILED_ALTAR_GRAVEBOUND_DEBUFF_ID = 1286837
COILED_ALTAR_GRAVEBOUND_PENALTY_ABILITY_IDS = {1297906, 1308330}
# How soon after Gravebound falls off its penalty hit can land and still count as the dead
# player's own ghosts rather than a bystander caught in someone else's explosion: confirmed
# against every ingested pull's Gravebound-penalty death (report 1zwWVX7jQTPbv9gf and others) --
# every one where the dead player had actually carried the debuff landed within 1735ms of it
# falling off; the remaining deaths to the same ability ids had no Gravebound debuff on that
# player at all, confirming the two cases are genuinely distinguishable rather than a
# tolerance/measurement gap.
COILED_ALTAR_GRAVEBOUND_PENALTY_WINDOW_MS = 2_000


def coiled_altar_gravebound_deaths(
    deaths: list[dict[str, Any]],
    debuffs: list[dict[str, Any]],
    name_to_id: dict[str, int],
) -> set[int]:
    """timestamp_ms of every Coiled Altar death actually caused by the player's own Gravebound
    debuff running out with ghosts left uncollected, rather than a bystander caught in someone
    else's explosion or a death to unrelated damage that merely happened while Gravebound was
    also active: a death to the penalty ability
    (COILED_ALTAR_GRAVEBOUND_PENALTY_ABILITY_IDS) where the dead player themselves had Gravebound
    (COILED_ALTAR_GRAVEBOUND_DEBUFF_ID) active, or had just had it fall off, within
    COILED_ALTAR_GRAVEBOUND_PENALTY_WINDOW_MS. Shown as a note wherever the death is shown
    (fight.html's coiled_altar_gravebound_death_note). Empty for every boss but The Coiled Altar,
    since that debuff id never appears elsewhere.
    """
    intervals = build_debuff_intervals_by_id(debuffs)
    flagged: set[int] = set()
    for death in deaths:
        if (
            death.get("killing_ability_id")
            not in COILED_ALTAR_GRAVEBOUND_PENALTY_ABILITY_IDS
        ):
            continue
        target_id = name_to_id.get(death["player"])
        if target_id is None:
            continue
        ts = death["timestamp_ms"]
        spans = intervals.get((target_id, COILED_ALTAR_GRAVEBOUND_DEBUFF_ID), [])
        if any(
            start <= ts
            and (end is None or ts - end <= COILED_ALTAR_GRAVEBOUND_PENALTY_WINDOW_MS)
            for start, end in spans
        ):
            flagged.add(ts)
    return flagged


# The Coiled Altar-specific: Guillotine (first phase, ability id 1283594) / Grim Guillotine
# (last phase, id 1299296) hits the raid, splitting its damage across whoever it lands on --
# survivable if it lands on at least COILED_ALTAR_SOAK_MIN_SOAKERS people, since the raid is
# meant to alternate two groups intercepting it each time it fires. If fewer than that
# intercept it, the split isn't enough to make it survivable for them *and* the rest of the
# raid additionally takes an unsplit hit from Execution (1283606) / Grim Execution (1299301) --
# confirmed against every ingested Heroic/Normal pull (report 1zwWVX7jQTPbv9gf and others): every
# occurrence with fewer than 5 Guillotine/Grim Guillotine targets also hit everyone alive,
# soakers included, with Execution/Grim Execution at the same moment.
COILED_ALTAR_SOAK_ABILITY_IDS = {1283594, 1299296}
COILED_ALTAR_SOAK_FAIL_ABILITY_IDS = {1283606, 1299301}
COILED_ALTAR_SOAK_MIN_SOAKERS = 5
# Confirmed against every ingested pull: a single occurrence's Guillotine/Execution events
# (whether split cleanly or not) land within 0-69ms of each other, while separate occurrences
# are 85000ms+ apart.
COILED_ALTAR_SOAK_CLUSTER_WINDOW_MS = 100
# Being hit by Guillotine/Grim Guillotine applies a same-named debuff (1307425/1307652 -- a
# different id than the damage ability itself) that lingers long after the hit; getting hit
# again while it's still up is fatal even in an otherwise-properly-split occurrence, since the
# raid is meant to alternate two groups and coming back around before your own mark falls off
# means you took a hit meant for the other group's turn. Confirmed against two real ingested
# Heroic pulls (fights 1373/1374, report 1zwWVX7jQTPbv9gf): Timygosa was hit by Guillotine in
# occurrence 1 (marking them at 48011/48007), then hit again in occurrence 2 (~85s later) while
# that mark was still open -- WCL logs the second hit as an applydebuffstack rather than a fresh
# applydebuff -- and that second hit is what killed them; a survivor hit in the same occurrence
# (e.g. Anointedpala) had their mark fall off cleanly ~100s after being applied, well before
# their group's next turn ~5 minutes later.
COILED_ALTAR_SOAK_MARKER_DEBUFF_IDS = {1307425, 1307652}
# The player Guillotine/Grim Guillotine is aimed at gets a targeting debuff (1283485 / 1299266)
# ~5s before the hit, removed as it lands; the group soaks by standing with them. Confirmed
# against all 58 stored occurrences (44 Guillotine, 14 Grim Guillotine): exactly one player
# gets it per occurrence, 4986-5190ms before the hit, always matching the boss's own targeted
# cast (1283489 / 1299267, ~1.5s before), and that player is always among those hit. The
# lookback just needs to clear ~5s while staying far below the 85s+ gap between occurrences.
COILED_ALTAR_SOAK_TARGET_DEBUFF_IDS = {1283485, 1299266}
COILED_ALTAR_SOAK_TARGET_LOOKBACK_MS = 10_000


def _coiled_altar_soak_target(
    debuffs: list[dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    timestamp_ms: int,
) -> dict[str, Any] | None:
    """{player, class} of whoever carried the targeting debuff (see
    COILED_ALTAR_SOAK_TARGET_DEBUFF_IDS) for the occurrence landing at timestamp_ms, or None if
    no application falls in the lookback window (or its target isn't a known actor)."""
    applications = [
        e
        for e in debuffs
        if e.get("type") == "applydebuff"
        and e.get("abilityGameID") in COILED_ALTAR_SOAK_TARGET_DEBUFF_IDS
        and 0 <= timestamp_ms - e["timestamp"] <= COILED_ALTAR_SOAK_TARGET_LOOKBACK_MS
    ]
    if not applications:
        return None
    latest = max(applications, key=lambda e: e["timestamp"])
    actor = actor_lookup.get(latest["targetID"])
    if actor is None:
        return None
    return {"player": actor["name"], "class": actor.get("class")}


def coiled_altar_soak_sequences(
    damage_taken: list[dict[str, Any]],
    debuffs: list[dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    deaths_by_player: dict[str, dict[str, Any]],
    roster: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every occurrence of Coiled Altar's Guillotine/Grim Guillotine group soak, one entry per
    cast rather than grouped into fixed-size sequences (unlike Twin Fangs' three-wave Group
    Soak, this fires a single hit each time rather than a fixed pattern). Empty for every boss
    but The Coiled Altar, since COILED_ALTAR_SOAK_ABILITY_IDS never appears elsewhere.

    Each entry is {timestamp_ms, group: 1 | 2, target: {player, class} | None,
    soaked: [{player, class, already_marked}, ...], enough: bool, dead: [{player, class}, ...]}.
    `target` is who the hit was aimed at (see _coiled_altar_soak_target); they're hit too, so
    they also appear in `soaked`. `soaked` is whoever Guillotine/Grim Guillotine
    landed on regardless of `enough` (see that field's own docstring in
    COILED_ALTAR_SOAK_ABILITY_IDS' comment for why a too-small group still counts as having
    intercepted it), sorted by name. `already_marked` is whether that player was hit while still
    carrying an earlier occurrence's Guillotine/Grim Guillotine debuff (see
    COILED_ALTAR_SOAK_MARKER_DEBUFF_IDS) -- always fatal, so worth calling out even inside an
    `enough` occurrence. `enough` is whether the occurrence met COILED_ALTAR_SOAK_MIN_SOAKERS.
    `group` alternates 1/2 by occurrence order, confirmed against every multi-occurrence ingested
    pull: the same roster half reappears every other occurrence. `dead` is roster members not in
    `soaked` who had already died by this occurrence's timestamp -- shown alongside each
    occurrence so a raid-wide wipe cascade after an earlier death doesn't read as though the
    other group's members were all somehow present but skipped.
    """
    events = [
        e
        for e in damage_taken
        if e.get("abilityGameID")
        in COILED_ALTAR_SOAK_ABILITY_IDS | COILED_ALTAR_SOAK_FAIL_ABILITY_IDS
    ]
    if not events:
        return []
    events = sorted(events, key=lambda e: e["timestamp"])

    clusters: list[list[dict[str, Any]]] = []
    for event in events:
        if (
            clusters
            and event["timestamp"] - clusters[-1][-1]["timestamp"]
            <= COILED_ALTAR_SOAK_CLUSTER_WINDOW_MS
        ):
            clusters[-1].append(event)
        else:
            clusters.append([event])

    marker_intervals = build_debuff_intervals_by_id(debuffs)

    def already_marked(target_id: int, ts: int) -> bool:
        for marker_id in COILED_ALTAR_SOAK_MARKER_DEBUFF_IDS:
            for start, end in marker_intervals.get((target_id, marker_id), []):
                if start < ts - COILED_ALTAR_SOAK_CLUSTER_WINDOW_MS and (
                    end is None or ts <= end
                ):
                    return True
        return False

    sequences = []
    for occurrence_number, cluster in enumerate(clusters):
        timestamp_ms = cluster[0]["timestamp"]
        soaked_ids = {
            e["targetID"]
            for e in cluster
            if e["abilityGameID"] in COILED_ALTAR_SOAK_ABILITY_IDS
        }
        soaked = sorted(
            (
                {
                    "player": actor_lookup[tid]["name"],
                    "class": actor_lookup[tid].get("class"),
                    "already_marked": already_marked(tid, timestamp_ms),
                }
                for tid in soaked_ids
                if tid in actor_lookup
            ),
            key=lambda p: p["player"],
        )
        soaked_names = {p["player"] for p in soaked}
        dead = sorted(
            (
                {"player": r["name"], "class": r["class"]}
                for r in roster
                if r["name"] not in soaked_names
                and r["name"] in deaths_by_player
                and deaths_by_player[r["name"]]["timestamp_ms"] <= timestamp_ms
            ),
            key=lambda p: p["player"],
        )
        sequences.append(
            {
                "timestamp_ms": timestamp_ms,
                "group": 1 if occurrence_number % 2 == 0 else 2,
                "target": _coiled_altar_soak_target(
                    debuffs, actor_lookup, timestamp_ms
                ),
                "soaked": soaked,
                "enough": len(soaked) >= COILED_ALTAR_SOAK_MIN_SOAKERS,
                "dead": dead,
            }
        )
    return sequences


def coiled_altar_soak_participation(
    soak_sequences: list[dict[str, Any]],
    deaths_by_player: dict[str, dict[str, Any]],
    roster: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Roster members who never soaked Guillotine/Grim Guillotine all pull, split into a real
    assignment miss (`missed`) vs. already dead before the raid's first occurrence and so never
    had a chance (`dead`).

    Empty (`{}`, not just empty lists) until there have been at least two occurrences: with only
    one, half the raid's alternating soak groups legitimately hasn't had a turn yet, so listing
    them as a miss would be a false positive on every single pull. Once a second occurrence has
    happened, both groups have had at least one turn, so anyone still absent from every
    occurrence's `soaked` list is worth flagging.
    """
    if len(soak_sequences) < 2:
        return {}
    soaked_anywhere = {p["player"] for seq in soak_sequences for p in seq["soaked"]}
    not_soaked = [r for r in roster if r["name"] not in soaked_anywhere]
    first_ts = soak_sequences[0]["timestamp_ms"]
    missed = sorted(
        (
            {"player": r["name"], "class": r["class"]}
            for r in not_soaked
            if not (
                r["name"] in deaths_by_player
                and deaths_by_player[r["name"]]["timestamp_ms"] <= first_ts
            )
        ),
        key=lambda p: p["player"],
    )
    dead = sorted(
        (
            {"player": r["name"], "class": r["class"]}
            for r in not_soaked
            if r["name"] in deaths_by_player
            and deaths_by_player[r["name"]]["timestamp_ms"] <= first_ts
        ),
        key=lambda p: p["player"],
    )
    return {"missed": missed, "dead": dead}


def coiled_altar_soak_death_context(
    soak_sequences: list[dict[str, Any]],
    deaths_by_player: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """For every roster member killed by Coiled Altar's group soak, either directly
    (Guillotine/Grim Guillotine, COILED_ALTAR_SOAK_ABILITY_IDS -- the split damage still killed
    them) or by the raid-wide shortfall hit (Execution/Grim Execution,
    COILED_ALTAR_SOAK_FAIL_ABILITY_IDS -- too few people intercepted it), which occurrence and
    who else was actually in the (possibly too-small) soaking group.

    Matched by proximity, same reasoning as group_soak_death_context: the nearest occurrence's
    timestamp_ms to the death's own timestamp_ms.

    Returns {player: {"kind": "soaked" | "unsoaked", "enough": bool, "already_marked": bool,
    "co_soakers": [...]}} -- "soaked" is a direct Guillotine/Grim Guillotine kill (co_soakers
    excludes the dead player; "already_marked" is whether they were hit while still carrying an
    earlier occurrence's mark, see COILED_ALTAR_SOAK_MARKER_DEBUFF_IDS -- always False for
    "unsoaked", since that death is caused by the raid-wide shortfall hit, not the marker).
    "unsoaked" is an Execution/Grim Execution kill (co_soakers is simply that occurrence's whole
    too-small soaked list, since the dead player wasn't in it). Empty for every boss but The
    Coiled Altar, and omits any death that can't be matched to an occurrence (shouldn't happen
    on a real pull).
    """
    context: dict[str, dict[str, Any]] = {}
    for player, death in deaths_by_player.items():
        kind = None
        if death.get("killing_ability_id") in COILED_ALTAR_SOAK_ABILITY_IDS:
            kind = "soaked"
        elif death.get("killing_ability_id") in COILED_ALTAR_SOAK_FAIL_ABILITY_IDS:
            kind = "unsoaked"
        else:
            continue
        candidates = (
            [
                seq
                for seq in soak_sequences
                if any(p["player"] == player for p in seq["soaked"])
            ]
            if kind == "soaked"
            else soak_sequences
        )
        if not candidates:
            continue
        best = min(
            candidates, key=lambda seq: abs(seq["timestamp_ms"] - death["timestamp_ms"])
        )
        co_soakers = [p for p in best["soaked"] if p["player"] != player]
        already_marked = kind == "soaked" and any(
            p["player"] == player and p["already_marked"] for p in best["soaked"]
        )
        context[player] = {
            "kind": kind,
            "enough": best["enough"],
            "already_marked": already_marked,
            "co_soakers": co_soakers,
        }
    return context


# The Coiled Altar-specific: Wail of Terror (begincast ability id 1286399) is a boss cast worth
# tracking who interrupts it and how promptly. Confirmed against the live WCL API (report
# 1zwWVX7jQTPbv9gf): a cast-time spell has no distinct "completed successfully" event in the
# Casts table to measure a full duration against -- only `begincast`, and a `cast` event that
# (cross-checked against every ingested pull with any real interrupts) coincides almost exactly
# with the Interrupts table's own interrupt event, not with the cast bar's natural end. So there's
# no reliable way to compute time *remaining* when kicked; elapsed_ms (time into the cast) is
# reported instead, which needs no assumed cast-time constant.
COILED_ALTAR_WAIL_OF_TERROR_BEGINCAST_ABILITY_ID = 1286399


def coiled_altar_wail_of_terror_interrupts(
    interrupts: list[dict[str, Any]],
    boss_casts: list[dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every successful interrupt of Coiled Altar's Wail of Terror, in cast order: who kicked
    it, with what, and elapsed_ms (how far into the cast it landed -- see
    COILED_ALTAR_WAIL_OF_TERROR_BEGINCAST_ABILITY_ID's comment for why this isn't time
    remaining). Empty for every boss but The Coiled Altar, since that begincast ability id never
    appears elsewhere.

    Matched by finding, for each Interrupts-table event whose extraAbilityGameID is Wail of
    Terror's begincast id, the latest `begincast` event for the same boss actor (targetID/
    targetInstance on the interrupt == sourceID/sourceInstance on the begincast) at or before the
    interrupt's own timestamp -- the cast currently in progress on that specific boss instance.
    """
    begincasts = sorted(
        (
            e
            for e in boss_casts
            if e.get("abilityGameID")
            == COILED_ALTAR_WAIL_OF_TERROR_BEGINCAST_ABILITY_ID
            and e.get("type") == "begincast"
        ),
        key=lambda e: e["timestamp"],
    )
    entries = []
    for interrupt in interrupts:
        if (
            interrupt.get("extraAbilityGameID")
            != COILED_ALTAR_WAIL_OF_TERROR_BEGINCAST_ABILITY_ID
        ):
            continue
        ts = interrupt["timestamp"]
        matching_begincast = max(
            (
                b
                for b in begincasts
                if b["timestamp"] <= ts
                and b.get("sourceID") == interrupt.get("targetID")
                and b.get("sourceInstance") == interrupt.get("targetInstance")
            ),
            key=lambda b: b["timestamp"],
            default=None,
        )
        if matching_begincast is None:
            continue
        source_id = interrupt.get("sourceID")
        actor = actor_lookup.get(source_id, {})
        entries.append(
            {
                "timestamp_ms": ts,
                "player": actor.get("name"),
                "class": actor.get("class"),
                "ability_id": interrupt.get("abilityGameID"),
                "ability_name": interrupt.get("ability_name"),
                "ability_icon": interrupt.get("ability_icon"),
                "elapsed_ms": ts - matching_begincast["timestamp"],
            }
        )
    return sorted(entries, key=lambda e: e["timestamp_ms"])


# The Coiled Altar-specific: Unnerving Fixation (debuff id 1285911) spawns a ghost that chases
# whoever it's applied to. The boss's frontal cleave (Sever, Soul Sever, or Blighted Sever
# depending on phase) also hits any ghost standing in its arc, clearing Unnerving Fixation for
# everyone it catches at the same instant -- so a clean catch shows up as a cluster of
# near-simultaneous removedebuff events, without needing to hardcode which spell is "the
# frontal". Confirmed against every ingested pull across reports 1zwWVX7jQTPbv9gf,
# WC9ncPAHavyfGq3Q, 8m6CLWbFZqkR4VfX: a caught wave's removals land within 0-50ms of each other
# (up to 495ms once), while any leftover ghost's removal is always tens of seconds from any
# other -- COILED_ALTAR_FIXATION_CLEAR_CLUSTER_WINDOW_MS (500) safely separates the two. A
# leftover ghost that isn't caught survives to reach its target instead: Mind Control
# (COILED_ALTAR_MIND_CONTROL_ABILITY_ID) applies within COILED_ALTAR_FIXATION_MC_LINK_WINDOW_MS
# of Unnerving Fixation falling off that same player in every such case checked -- distinct from
# Mind Control's own unrelated periodic raid-wide waves (which never land near a Fixation
# removal, confirmed by the same pulls). A leftover ghost with no nearby Mind Control application
# just ran out its own duration without reaching anyone.
COILED_ALTAR_UNNERVING_FIXATION_DEBUFF_ID = 1285911
COILED_ALTAR_FIXATION_CLEAR_CLUSTER_WINDOW_MS = 500
COILED_ALTAR_FIXATION_MC_LINK_WINDOW_MS = 100

# The Coiled Altar-specific, Mythic only: two Unnerving Fixation ghosts touching each other
# apply Malevolent Resonance (debuff id 1310744; its damage, id 1312132, ticks ~635k unmitigated
# every ~1s for up to 5s, fatal without a major defensive) to BOTH ghosts' fixated targets,
# wherever those players are standing. Resonance is cast by the boss, not a ghost, so which ghost
# caused a hit is read from the Unnerving Fixation the hit player was carrying (each ghost is its
# own sourceInstance). Confirmed against all 24 Mythic pulls of report Xha3Py1YvWpH9ARG:
#   - the two halves of one collision don't always land on the same millisecond, but always
#     within COILED_ALTAR_COLLISION_PAIR_WINDOW_MS of each other (up to 800ms apart seen);
#   - a ghost whose target dies re-fixates someone new within milliseconds, and two collided
#     ghosts stay stacked, so each keeps hitting its next target: chains of up to 4 hits per
#     ghost, each within COILED_ALTAR_COLLISION_CHAIN_WINDOW_MS of the previous (6.0s max gap
#     seen; the same ghost's next hit after a real break was 19.8s later);
#   - a hit player's Fixation can fall off up to ~420ms before their Resonance lands
#     (COILED_ALTAR_COLLISION_GHOST_LOOKBACK_MS covers it);
#   - Resonance and that player's Fixation fall off within a few ms of each other when the
#     player dies to it, and the death itself lands within ~50ms after
#     (COILED_ALTAR_COLLISION_DEATH_WINDOW_MS).
COILED_ALTAR_MALEVOLENT_RESONANCE_DEBUFF_ID = 1310744
COILED_ALTAR_COLLISION_PAIR_WINDOW_MS = 1_000
COILED_ALTAR_COLLISION_CHAIN_WINDOW_MS = 10_000
COILED_ALTAR_COLLISION_GHOST_LOOKBACK_MS = 1_000
COILED_ALTAR_COLLISION_DEATH_WINDOW_MS = 250
COILED_ALTAR_FIXATION_RESONANCE_DEATH_LINK_MS = 100


def coiled_altar_unnerving_fixation_violations(
    debuffs: list[dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every case of Coiled Altar's Unnerving Fixation ghost not being caught by the frontal
    alongside the rest of its wave -- see the module comment above for how a clean wave-catch is
    detected (clustered removals) without hardcoding which spell is the frontal.

    Each entry is {player, class, applied_ts, removed_ts, kind}, `kind` being "mind_controlled"
    (the ghost reached its target and Mind Controlled them -- confirmed by a Mind Control
    application landing at essentially the same moment) or "not_cleared" (the debuff simply ran
    its own course, with no clustered wave-clear and no Mind Control following). Sorted by
    removed_ts. Empty for every boss but The Coiled Altar, since that debuff id never appears
    elsewhere.

    A Fixation that ends together with its player's Malevolent Resonance (Mythic's ghost
    collision, see coiled_altar_ghost_collisions) is skipped: the player died to the collision
    and the ghost moved on to someone else, which coiled_altar_ghost_collisions already shows,
    rather than the ghost having escaped the frontal.
    """
    intervals = build_debuff_intervals_by_id(debuffs)
    fixation_ends = sorted(
        (
            (target_id, start, end)
            for (target_id, ability_id), spans in intervals.items()
            if ability_id == COILED_ALTAR_UNNERVING_FIXATION_DEBUFF_ID
            for start, end in spans
            if end is not None
        ),
        key=lambda iv: iv[2],
    )

    clusters: list[list[tuple[int, int, int]]] = []
    for interval in fixation_ends:
        if (
            clusters
            and interval[2] - clusters[-1][-1][2]
            <= COILED_ALTAR_FIXATION_CLEAR_CLUSTER_WINDOW_MS
        ):
            clusters[-1].append(interval)
        else:
            clusters.append([interval])

    mc_apply_timestamps: dict[int, list[int]] = defaultdict(list)
    for e in debuffs:
        if (
            e.get("type") == "applydebuff"
            and e.get("abilityGameID") == COILED_ALTAR_MIND_CONTROL_ABILITY_ID
        ):
            mc_apply_timestamps[e["targetID"]].append(e["timestamp"])

    resonance_ends: dict[int, list[int]] = defaultdict(list)
    for (target_id, ability_id), spans in intervals.items():
        if ability_id == COILED_ALTAR_MALEVOLENT_RESONANCE_DEBUFF_ID:
            resonance_ends[target_id].extend(end for _, end in spans if end is not None)

    violations = []
    for cluster in clusters:
        if len(cluster) >= 2:
            continue
        target_id, start, end = cluster[0]
        actor = actor_lookup.get(target_id)
        if actor is None:
            continue
        if any(
            abs(end - resonance_end) <= COILED_ALTAR_FIXATION_RESONANCE_DEATH_LINK_MS
            for resonance_end in resonance_ends.get(target_id, [])
        ):
            continue
        mind_controlled = any(
            abs(end - ts) <= COILED_ALTAR_FIXATION_MC_LINK_WINDOW_MS
            for ts in mc_apply_timestamps.get(target_id, [])
        )
        violations.append(
            {
                "player": actor["name"],
                "class": actor.get("class"),
                "applied_ts": start,
                "removed_ts": end,
                "kind": "mind_controlled" if mind_controlled else "not_cleared",
            }
        )
    return sorted(violations, key=lambda v: v["removed_ts"])


def _coiled_altar_fixation_spans(
    debuffs: list[dict[str, Any]],
) -> dict[int, list[tuple[int, int | None, tuple[Any, Any]]]]:
    """(start, end, ghost) Unnerving Fixation spans per target id, `ghost` being the chasing
    ghost's (sourceID, sourceInstance). Kept per ghost, unlike build_debuff_intervals_by_id,
    since a ghost hands off to a new target when its old one dies.
    """
    spans: dict[int, list[tuple[int, int | None, tuple[Any, Any]]]] = defaultdict(list)
    open_applies: dict[tuple[int, tuple[Any, Any]], int] = {}
    fixation_events = sorted(
        (
            e
            for e in debuffs
            if e.get("abilityGameID") == COILED_ALTAR_UNNERVING_FIXATION_DEBUFF_ID
        ),
        key=lambda e: e["timestamp"],
    )
    for event in fixation_events:
        ghost = (event.get("sourceID"), event.get("sourceInstance"))
        key = (event["targetID"], ghost)
        if event["type"] == "applydebuff":
            open_applies[key] = event["timestamp"]
        elif event["type"] == "removedebuff":
            start = open_applies.pop(key, None)
            if start is not None:
                spans[event["targetID"]].append((start, event["timestamp"], ghost))
    for (target_id, ghost), start in open_applies.items():
        spans[target_id].append((start, None, ghost))
    return spans


def _coiled_altar_hit_ghost(
    fixation_spans: dict[int, list[tuple[int, int | None, tuple[Any, Any]]]],
    target_id: int,
    timestamp_ms: int,
) -> tuple[Any, Any] | None:
    """The ghost chasing target_id when their Malevolent Resonance landed at timestamp_ms: the
    latest-started Fixation still active then, or fallen off no more than
    COILED_ALTAR_COLLISION_GHOST_LOOKBACK_MS earlier. None if they had no Fixation at all.
    """
    candidates = [
        (start, ghost)
        for start, end, ghost in fixation_spans.get(target_id, [])
        if start <= timestamp_ms
        and (
            end is None
            or timestamp_ms - end <= COILED_ALTAR_COLLISION_GHOST_LOOKBACK_MS
        )
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda c: c[0])[1]


def _coiled_altar_matching_collision(
    collisions: list[dict[str, Any]],
    ghost: tuple[Any, Any] | None,
    timestamp_ms: int,
) -> dict[str, Any] | None:
    """The in-progress collision a Malevolent Resonance hit at timestamp_ms belongs to: either
    the other half of a collision that started within COILED_ALTAR_COLLISION_PAIR_WINDOW_MS, or
    the next link in a chain of `ghost` (already part of that collision) hitting again within
    COILED_ALTAR_COLLISION_CHAIN_WINDOW_MS of the collision's last hit. None starts a new one.
    """
    for collision in reversed(collisions):
        if (
            timestamp_ms - collision["timestamp_ms"]
            <= COILED_ALTAR_COLLISION_PAIR_WINDOW_MS
        ):
            return collision
        if (
            ghost in collision["ghost_hits"]
            and timestamp_ms - collision["last_ts"]
            <= COILED_ALTAR_COLLISION_CHAIN_WINDOW_MS
        ):
            return collision
    return None


def coiled_altar_ghost_collisions(
    debuffs: list[dict[str, Any]],
    deaths: list[dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every Mythic Coiled Altar ghost collision (Malevolent Resonance), in time order -- see
    COILED_ALTAR_MALEVOLENT_RESONANCE_DEBUFF_ID's comment for the mechanic and the confirmed
    timings the grouping relies on.

    Each entry is {timestamp_ms, ghosts}: `ghosts` is one {"hits": [...]} per ghost involved, in
    order of its first hit, `hits` being every player that ghost's collision hit in turn as it
    kept re-fixating new targets while still stacked with the other ghost(s). A hit is
    {player, class, timestamp_ms, death_ts, initial}: `death_ts` is the matching entry of
    `deaths` (Fight.analysis deaths, so it lines up with the death log) if they died with
    Resonance on them, else None; `initial` marks the hits from the collision itself rather than
    the chain after it. A hit whose player had no Fixation to attribute it to is its own ghost.
    A collision with only one ghost means the other ghost's target took no Resonance at all.
    Empty for every boss but The Coiled Altar, and for any difficulty below Mythic, since that
    debuff id never appears there.
    """
    fixation_spans = _coiled_altar_fixation_spans(debuffs)
    resonance_hits = sorted(
        (start, target_id, end)
        for (target_id, ability_id), spans in build_debuff_intervals_by_id(
            debuffs
        ).items()
        if ability_id == COILED_ALTAR_MALEVOLENT_RESONANCE_DEBUFF_ID
        for start, end in spans
    )
    death_ts_by_player: dict[str, list[int]] = defaultdict(list)
    for death in deaths:
        death_ts_by_player[death["player"]].append(death["timestamp_ms"])

    collisions: list[dict[str, Any]] = []
    for start, target_id, end in resonance_hits:
        actor = actor_lookup.get(target_id)
        if actor is None:
            continue
        ghost = _coiled_altar_hit_ghost(fixation_spans, target_id, start)
        collision = _coiled_altar_matching_collision(collisions, ghost, start)
        if collision is None:
            collision = {"timestamp_ms": start, "last_ts": start, "ghost_hits": {}}
            collisions.append(collision)
        ghost_key = ghost if ghost is not None else ("unattributed", target_id, start)
        ghost_hits = collision["ghost_hits"].setdefault(ghost_key, [])
        ghost_hits.append(
            {
                "player": actor["name"],
                "class": actor.get("class"),
                "timestamp_ms": start,
                "death_ts": next(
                    (
                        ts
                        for ts in death_ts_by_player.get(actor["name"], [])
                        if start <= ts
                        and (
                            end is None
                            or ts - end <= COILED_ALTAR_COLLISION_DEATH_WINDOW_MS
                        )
                    ),
                    None,
                ),
                "initial": not ghost_hits
                and start - collision["timestamp_ms"]
                <= COILED_ALTAR_COLLISION_PAIR_WINDOW_MS,
            }
        )
        collision["last_ts"] = start
    return [
        {
            "timestamp_ms": c["timestamp_ms"],
            "ghosts": [{"hits": hits} for hits in c["ghost_hits"].values()],
        }
        for c in collisions
    ]


def coiled_altar_ghost_collision_deaths(
    collisions: list[dict[str, Any]],
) -> dict[tuple[str, int], dict[str, Any]]:
    """(player, death timestamp_ms) -> {collision_ts, partners} for every death in
    coiled_altar_ghost_collisions' output, shown as a note wherever the death is shown
    (fight.html's coiled_altar_ghost_collision_death_note). `partners` is the other players hit
    by the collision itself ({player, class} each) for a death from the collision, or None for a
    death further down the chain (picked up a ghost still stacked from that collision).
    """
    notes: dict[tuple[str, int], dict[str, Any]] = {}
    for collision in collisions:
        hits = [hit for ghost in collision["ghosts"] for hit in ghost["hits"]]
        initial_hits = [hit for hit in hits if hit["initial"]]
        for hit in hits:
            if hit["death_ts"] is None:
                continue
            partners = (
                [
                    {"player": other["player"], "class": other["class"]}
                    for other in initial_hits
                    if other is not hit
                ]
                if hit["initial"]
                else None
            )
            notes[(hit["player"], hit["death_ts"])] = {
                "collision_ts": collision["timestamp_ms"],
                "partners": partners,
            }
    return notes


# The Coiled Altar-specific, Mythic: a ghost only moves while its fixated player isn't looking
# at it, so a collision means at least one ghost was moving. WCL never logs a ghost's position
# while it chases (confirmed against the live API: a ghost carries x/y only on its spawn-time
# casts, see FightRawEvents.coiled_altar_ghost_spawns), but a ghost whose player kept looking
# at it never left its spawn point. So each initially-hit player is scored by how far their
# facing turned away from their own ghost's spawn point at worst in the
# COILED_ALTAR_MOVER_WINDOW_MS before the collision, and the most turned-away is the likely
# mover. Confirmed against report Xha3Py1YvWpH9ARG's 12 two-or-more-ghost collisions: every
# player whose ghost evidently stayed put peaked at <=29 degrees, every evident mover at >=33,
# and a few pairs both peaked well past COILED_ALTAR_MOVER_ALSO_TURNED_DEG (both ghosts
# moving). A ghost that had already been fixated on someone else before (it re-targets when its
# player dies) may have moved since spawning, so that player isn't scored. WCL `facing` is
# hundredths of a radian, matching atan2(-dy, dx) on raw x/y (y inverted, see
# bot/wcl_positions.py's module docstring): calibrated against ~1000 running samples, players'
# facing vs their own direction of travel.
COILED_ALTAR_GHOST_SPAWN_ABILITY_ID = 1285847
COILED_ALTAR_MOVER_WINDOW_MS = 3_000
COILED_ALTAR_MOVER_ALSO_TURNED_DEG = 45


def _facing_samples_by_actor(
    event_lists: list[list[dict[str, Any]]],
) -> dict[int, list[tuple[int, int, int, int]]]:
    """(timestamp, x, y, facing) per actor id, from every event carrying a position sample:
    WCL's resourceActor says whose position it is (1 = source, 2 = target).
    """
    samples: dict[int, set[tuple[int, int, int, int]]] = defaultdict(set)
    for events in event_lists:
        for e in events:
            if "facing" not in e or "x" not in e:
                continue
            resource_actor = e.get("resourceActor")
            if resource_actor == 1:
                actor_id = e.get("sourceID")
            elif resource_actor == 2:
                actor_id = e.get("targetID")
            else:
                continue
            samples[actor_id].add((e["timestamp"], e["x"], e["y"], e["facing"]))
    return {actor_id: sorted(s) for actor_id, s in samples.items()}


def _degrees_turned_from(
    sample: tuple[int, int, int, int], point: tuple[int, int]
) -> float:
    """How far (0-180 degrees) a (timestamp, x, y, facing) sample faces away from point."""
    _, x, y, facing = sample
    toward = math.atan2(-(point[1] - y), point[0] - x)
    turned = (facing / 100 - toward + math.pi) % (2 * math.pi) - math.pi
    return abs(math.degrees(turned))


def _coiled_altar_worst_turn(
    target_id: int,
    hit_ts: int,
    collision_ts: int,
    fixation_spans: dict[int, list[tuple[int, int | None, tuple[Any, Any]]]],
    spawns: dict[tuple[Any, Any], tuple[int, int]],
    facing_samples: dict[int, list[tuple[int, int, int, int]]],
) -> int | None:
    """Worst degrees target_id turned from their ghost's spawn point in the window before
    collision_ts, or None if their ghost, its spawn, a still-at-spawn guarantee (no earlier
    target), or any facing sample in the window is missing.
    """
    ghost = _coiled_altar_hit_ghost(fixation_spans, target_id, hit_ts)
    spawn = spawns.get(ghost) if ghost is not None else None
    if spawn is None:
        return None
    fixated_since = max(
        start
        for start, _, span_ghost in fixation_spans[target_id]
        if span_ghost == ghost and start <= hit_ts
    )
    had_earlier_target = any(
        span_ghost == ghost and start < fixated_since
        for spans in fixation_spans.values()
        for start, _, span_ghost in spans
    )
    if had_earlier_target:
        return None
    window_start = max(fixated_since, collision_ts - COILED_ALTAR_MOVER_WINDOW_MS)
    turns = [
        _degrees_turned_from(s, spawn)
        for s in facing_samples.get(target_id, [])
        if window_start <= s[0] <= collision_ts
    ]
    return round(max(turns)) if turns else None


def coiled_altar_ghost_movers(
    collisions: list[dict[str, Any]],
    debuffs: list[dict[str, Any]],
    ghost_spawns: list[dict[str, Any]],
    position_event_lists: list[list[dict[str, Any]]],
    actor_lookup: dict[int, dict[str, Any]],
) -> dict[int, dict[str, Any]]:
    """collision timestamp_ms -> {turns, movers} for each coiled_altar_ghost_collisions entry:
    which initially-hit player most likely let their ghost move into the other(s) -- see
    COILED_ALTAR_GHOST_SPAWN_ABILITY_ID's comment for the method.

    `turns` is one {player, class, degrees} per initially-hit player, `degrees` being
    _coiled_altar_worst_turn's score (None when it can't be scored). `movers` is the
    highest-scoring player plus anyone else past COILED_ALTAR_MOVER_ALSO_TURNED_DEG, or empty
    when fewer than two players could be scored (nothing to compare against).
    position_event_lists is every raw event list that can carry a player's position sample.
    """
    if not collisions:
        return {}
    fixation_spans = _coiled_altar_fixation_spans(debuffs)
    spawns = {
        (e.get("sourceID"), e.get("sourceInstance")): (e["x"], e["y"])
        for e in ghost_spawns
    }
    facing_samples = _facing_samples_by_actor(position_event_lists)
    name_to_id = {info["name"]: actor_id for actor_id, info in actor_lookup.items()}

    result = {}
    for collision in collisions:
        turns = [
            {
                "player": hit["player"],
                "class": hit["class"],
                "degrees": _coiled_altar_worst_turn(
                    name_to_id[hit["player"]],
                    hit["timestamp_ms"],
                    collision["timestamp_ms"],
                    fixation_spans,
                    spawns,
                    facing_samples,
                ),
            }
            for ghost in collision["ghosts"]
            for hit in ghost["hits"]
            if hit["initial"]
        ]
        scored = sorted(
            (t for t in turns if t["degrees"] is not None),
            key=lambda t: -t["degrees"],
        )
        movers = (
            [scored[0]["player"]]
            + [
                t["player"]
                for t in scored[1:]
                if t["degrees"] > COILED_ALTAR_MOVER_ALSO_TURNED_DEG
            ]
            if len(scored) >= 2
            else []
        )
        result[collision["timestamp_ms"]] = {"turns": turns, "movers": movers}
    return result


# Entombed Sentinels-specific: the encounter splits the raid into two fixed physical sides of
# 10, one per Sentinel. Side membership is the boss-applied Mark of Acid (id 1284500) / Mark of
# Blood (id 1284506) debuff, applied in a ~10+10 cluster at the fight start. The two Sentinels
# swap sides at each intermission (Vashnik's Concealing Shadows cast, id 1297724) and the Mark
# debuffs swap with them -- but the raid stays put, so a player's PHYSICAL side is fixed for the
# whole pull. It is read from the majority of a player's first few Marks: Mark of Acid -> "Left",
# Mark of Blood -> "Right", frozen from then on (a later opposite Mark just means the other
# Sentinel walked over). Voting over the opening handful of stacks rather than the single first
# one absorbs the common pull-start case where a player spawns on the wrong side, eats one stray
# tick of the wrong Mark, then flies across -- a first-Mark-only read would freeze them on the
# wrong side and then flag every correct stack after it as a violation.
#
# Two things are surfaced:
#   - Toxic Droplets (damage id 1284451): lots of small green circles spawn and anyone helps soak
#     them, taking as many as they can survive. A plain per-player pull-total soak count, tagged
#     with the soaker's fixed side. No pass/fail.
#   - Unstable Miasma: the boss marks one player (debuff id 1288260) and ~8s later a hit (damage
#     id 1288282) lands that the marked player's whole side must stack to split. Reconciled per
#     occurrence to that side's 10: who soaked, who was alive but didn't (flagged), who was
#     already dead. Soakers are read from the damage event, NOT the Clinging Murk debuff it
#     leaves behind -- that debuff is capped at 8 targets, so 10 soakers would leave 2 looking
#     like misses.
ENTOMBED_MARK_OF_ACID_DEBUFF_ID = 1284500
ENTOMBED_MARK_OF_BLOOD_DEBUFF_ID = 1284506
ENTOMBED_TOXIC_DROPLETS_DAMAGE_ID = 1284451
ENTOMBED_UNSTABLE_MIASMA_MARK_DEBUFF_ID = 1288260
ENTOMBED_UNSTABLE_MIASMA_HIT_DAMAGE_ID = 1288282
ENTOMBED_UNSTABLE_MIASMA_SOAK_WINDOW_MS = 12_000

# A player should only ever be gaining stacks of the one Mark that matches their side -- gaining
# the other side's Mark means they wandered across to stand near the wrong Sentinel. But which
# Mark is "correct" for a side isn't fixed like the side itself (see entombed_sentinels_sides):
# it flips at each intermission's Sentinel swap. Each Sentinel carries its own copy of a
# Vitriolic Stasis self-buff (same name, different ability id per Sentinel -- confirmed against
# a live report) for as long as the intermission runs; its removebuff, not its apply, is the
# anchor here, since the intermission's real length varies pull to pull (13.0s vs 9.0s across two
# swaps in one confirmed pull) and it's only ever interrupted -- never expires -- right as the
# swap actually happens. See FightRawEvents.boss_casts for how this gets folded into boss_casts
# at ingest time.
ENTOMBED_VITRIOLIC_STASIS_BUFF_NAME = "Vitriolic Stasis"
ENTOMBED_INTERMISSION_CLUSTER_MS = 5_000
# The correct-side Mark reapplying across the whole raid isn't instant once the Sentinels swap --
# confirmed against a real pull, the whole raid's actual re-mark landed 5.00s and 4.99s after the
# two Vitriolic Stasis removebuffs respectively (the Sentinels physically walking to their new
# side) -- so a stray old-side Mark refresh in that gap is the game catching up, not a real
# mistake. Give it 8s of grace after every swap before flagging resumes: comfortably past the
# 5.0s worst case seen, without being so long it swallows a genuine mistake made well into the
# next phase.
ENTOMBED_MARK_SWAP_GRACE_MS = 8_000
# Consecutive wrong-Mark gains from the same player are merged into one violation streak rather
# than one entry per reapplication tick, so a player who stood on the wrong side for a while
# shows as one mistake with a count/duration instead of a wall of near-duplicate entries.
ENTOMBED_MARK_VIOLATION_CLUSTER_MS = 10_000
# Both Marks pulse a stack onto every player near either Sentinel on the same ~5s cadence, and
# the two land within ~30ms of each other (confirmed against a real pull: 100327 vs 100352,
# 105314 vs 105345). A wrong gain is tagged "also_correct" when the player picked up a stack of
# their owed Mark within this window of it -- i.e. they clipped the wrong Sentinel while still
# standing in their own -- versus only the wrong Mark that tick. 1s comfortably spans the pair
# without ever reaching the next tick.
ENTOMBED_MARK_TICK_PAIR_MS = 1_000
# Absolute Mark-stack ceilings, per phase: a player whose Mark climbs over
# ENTOMBED_MARK_STACK_CAP_OPENER before the first Sentinel swap, or over
# ENTOMBED_MARK_STACK_CAP_POST_INTERMISSION in any phase after it, sat in a Sentinel's Mark
# pulse (~every 5s) too long. The opener is shorter, so its ceiling is lower. "Over" is strict:
# exactly the ceiling is fine.
ENTOMBED_MARK_STACK_CAP_OPENER = 9
ENTOMBED_MARK_STACK_CAP_POST_INTERMISSION = 17
# A player's fixed side is decided by a majority vote over their opening Mark gains (applydebuff
# + applydebuffstack), not just the single first one -- see the comment block above
# entombed_sentinels_sides for why. The vote covers gains within
# ENTOMBED_SIDE_VOTE_WINDOW_MS of the player's first Mark, capped at ENTOMBED_SIDE_VOTE_STACKS;
# Marks pulse ~every 5s so that's the first few of them, all before anyone has meaningfully
# drifted. Odd cap so a full vote can't tie; on a tie anyway (an exact split from clipping both
# Sentinels, or only two gains) it falls back to the earliest stack.
ENTOMBED_SIDE_VOTE_STACKS = 5
ENTOMBED_SIDE_VOTE_WINDOW_MS = 20_000

# Helical Toxins is a raid-wide "number above your head" mechanic: everyone gets a number and
# has to pair up with someone else so the two numbers sum to a fixed total, or take damage for
# every point they're short. The number itself is never a real Warcraft Logs stack -- confirmed
# against a live, completely unfiltered WCL query (no hostilityType, no source filter) for the
# exact debuff instance a player was carrying at the time: still just one applydebuff followed
# by one removedebuff, no applydebuffstack, no `stack` field anywhere, on either the debuff
# (Friendlies-hostility, NPC-sourced) or a self-applied buff. It's rendered client-side only
# from the aura's effect magnitude, which the combat log's aura-applied events don't carry.
#
# The number is recoverable indirectly, though: the periodic Helical Toxins hit (damage id
# 1284813, separate from the debuff id below) lands in clean bands that are small integer
# multiples of a per-pull base amount -- confirmed against every ingested Mythic pull, and cross-
# checked against a raider's own VOD (the x3 -> x1 read for their two intermissions matched what
# they saw on screen exactly). The multiplier holds constant for the player's whole time carrying
# the debuff (it doesn't tick down as they move around), so a single hit is enough to read it.
# The base itself isn't hardcoded: it's read per-pull as the smallest unmitigatedAmount seen on
# the ability that pull, since the exact figure is encounter tuning that could change with a
# hotfix (two base values were observed across the two Sentinels, ~15867 and ~16668 -- close
# enough together that dividing every hit by whichever is smaller and rounding still lands on the
# right multiplier for both).
ENTOMBED_HELICAL_TOXINS_DEBUFF_ID = 1284590
ENTOMBED_HELICAL_TOXINS_DAMAGE_ID = 1284813
ENTOMBED_HELICAL_TOXINS_ROUND_GAP_MS = 4_000
ENTOMBED_HELICAL_TOXINS_MAX_NUMBER = 4
# Two players' events for the same collision aren't always logged at the exact same millisecond
# -- confirmed against a real pull, two synced applydebuffstack events 1ms apart (WCL's own
# per-event ordering jitter, not a real gap in game time) -- so collision detection below
# clusters by proximity rather than exact timestamp equality.
ENTOMBED_HELICAL_TOXINS_COLLISION_SYNC_MS = 10

# Shifting Protovenom is a separate, Mythic-only Entombed Sentinels mechanic (confirmed absent
# from ingested Heroic pulls): 8 players are marked with a circle each intermission, 4 per side
# (confirmed against a real pull's own Left/Right split from Mark of Acid/Blood -- one wave of 4
# applies to all-Left, the next wave a fraction of a second later to all-Right). Each marked
# player has to find a same-side partner and clear together; unlike Helical Toxins the debuff
# never expires or re-stacks on its own -- it just sits until cleared, so an unresolved pair
# stalls the intermission rather than escalating. Getting too close to an *unmarked* player while
# still carrying it triggers Protovenom Eruption (damage id 1296962): an AoE hit landing on the
# marked player and whichever unmarked bystanders were nearby, unrelated to whether that marked
# player ever goes on to clear correctly.
ENTOMBED_SHIFTING_PROTOVENOM_DEBUFF_ID = 1296880
ENTOMBED_PROTOVENOM_ERUPTION_DAMAGE_ID = 1296962
ENTOMBED_PROTOVENOM_ROUND_GAP_MS = 4_000
# Same real-time-jitter reasoning as ENTOMBED_HELICAL_TOXINS_COLLISION_SYNC_MS above.
ENTOMBED_PROTOVENOM_SYNC_MS = 10


def entombed_sentinels_sides(
    debuffs: list[dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    roster: list[dict[str, Any]],
) -> dict[str, list[str]]:
    """The fixed Left/Right raid split for an Entombed Sentinels pull. Each player's side is a
    majority vote over their opening Mark gains (those within ``ENTOMBED_SIDE_VOTE_WINDOW_MS`` of
    their first, capped at ``ENTOMBED_SIDE_VOTE_STACKS``): more Mark of Acid -> "Left", more Mark
    of Blood -> "Right", ties broken by the earliest stack. Frozen from then on, since the raid
    holds its ground while only the Sentinels swap sides.
    ``{"left_players": [...], "right_players": [...]}`` (each sorted). Both empty for every other
    boss, since those debuff ids never appear elsewhere.
    """
    roster_names = {r["name"] for r in roster}
    # (ts, ability_id) per player, deduped per gain -- WCL emits a redundant refreshdebuff at the
    # same millisecond as most applydebuff/applydebuffstack events.
    gains_by_player: dict[str, list[tuple[int, int]]] = defaultdict(list)
    seen: set[tuple[Any, int, int]] = set()
    for e in debuffs:
        ability_id = e.get("abilityGameID")
        if ability_id not in (
            ENTOMBED_MARK_OF_ACID_DEBUFF_ID,
            ENTOMBED_MARK_OF_BLOOD_DEBUFF_ID,
        ) or e.get("type") not in ("applydebuff", "applydebuffstack", "refreshdebuff"):
            continue
        actor = actor_lookup.get(e.get("targetID"))
        if not actor or actor["name"] not in roster_names:
            continue
        ts = e["timestamp"]
        key = (e.get("targetID"), ability_id, ts)
        if key in seen:
            continue
        seen.add(key)
        gains_by_player[actor["name"]].append((ts, ability_id))

    side_by_player: dict[str, str] = {}
    for name, gains in gains_by_player.items():
        gains.sort()
        first_ts = gains[0][0]
        opening = [g for g in gains if g[0] - first_ts <= ENTOMBED_SIDE_VOTE_WINDOW_MS]
        window = opening[:ENTOMBED_SIDE_VOTE_STACKS]
        acid = sum(1 for _, a in window if a == ENTOMBED_MARK_OF_ACID_DEBUFF_ID)
        blood = len(window) - acid
        if acid == blood:
            side_by_player[name] = (
                "left" if window[0][1] == ENTOMBED_MARK_OF_ACID_DEBUFF_ID else "right"
            )
        else:
            side_by_player[name] = "left" if acid > blood else "right"
    return {
        "left_players": sorted(n for n, s in side_by_player.items() if s == "left"),
        "right_players": sorted(n for n, s in side_by_player.items() if s == "right"),
    }


def _entombed_side_label(sides: dict[str, list[str]], name: str) -> str:
    """ "Left" / "Right" / "Unknown" for `name` given a fixed `entombed_sentinels_sides` split."""
    if name in sides["left_players"]:
        return "Left"
    if name in sides["right_players"]:
        return "Right"
    return "Unknown"


def entombed_sentinels_green_circle_soaks(
    damage_taken: list[dict[str, Any]],
    sides: dict[str, list[str]],
    actor_lookup: dict[int, dict[str, Any]],
    roster: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Per-player Toxic Droplets (green circle) soak count for the whole pull, tagged with each
    player's fixed side. Informational only, no pass/fail.

    Returns ``[{player, class, side, soaked}]`` sorted by soak count descending then name --
    every Left/Right player is listed (``soaked`` 0 for anyone who never took one, shown red in
    the UI), plus any sideless player who did soak. Empty when `sides` has no split (non-Entombed
    boss) or no green circle was soaked at all this pull.
    """
    if not (sides["left_players"] or sides["right_players"]):
        return []

    roster_names = {r["name"] for r in roster}
    class_by_name = {r["name"]: r.get("class") for r in roster}
    counts: Counter[str] = Counter()
    for e in damage_taken:
        if (
            e.get("abilityGameID") != ENTOMBED_TOXIC_DROPLETS_DAMAGE_ID
            or e.get("type") != "damage"
        ):
            continue
        actor = actor_lookup.get(e.get("targetID"))
        if not actor or actor["name"] not in roster_names:
            continue
        counts[actor["name"]] += 1

    if not counts:
        return []

    names = set(sides["left_players"]) | set(sides["right_players"]) | set(counts)
    return sorted(
        (
            {
                "player": name,
                "class": class_by_name.get(name),
                "side": _entombed_side_label(sides, name),
                "soaked": counts.get(name, 0),
            }
            for name in names
        ),
        key=lambda p: (-p["soaked"], p["player"]),
    )


def entombed_sentinels_big_soaks(
    debuffs: list[dict[str, Any]],
    damage_taken: list[dict[str, Any]],
    sides: dict[str, list[str]],
    deaths_by_player: dict[str, dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    roster: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every Unstable Miasma side-stack soak in an Entombed Sentinels pull, one entry per marked
    player, sorted by hit time. Empty for every other boss (the mark debuff id never appears
    elsewhere) and when `sides` has no split.

    Each entry is ``{occurrence (1-based), side_label ("Left"/"Right"/"Unknown"), timestamp_ms,
    marked_player, marked_class, soaked, missed, dead, complete}``. `soaked`/`missed`/`dead` are
    ``{player, class}`` lists that reconcile to the marked player's whole (fixed) side plus the
    marked player. `complete` is whether the side-wide hit was found at all -- a pull that ended
    on the mark yields no `missed`. Soakers come from the damage event, not the 8-capped Clinging
    Murk debuff the hit leaves behind.
    """
    if not (sides["left_players"] or sides["right_players"]):
        return []

    marks = sorted(
        (e["timestamp"], e["targetID"])
        for e in debuffs
        if e.get("abilityGameID") == ENTOMBED_UNSTABLE_MIASMA_MARK_DEBUFF_ID
        and e.get("type") in ("applydebuff", "refreshdebuff")
    )
    if not marks:
        return []

    hits = sorted(
        (e["timestamp"], e["targetID"])
        for e in damage_taken
        if e.get("abilityGameID") == ENTOMBED_UNSTABLE_MIASMA_HIT_DAMAGE_ID
        and e.get("type") == "damage"
    )
    roster_names = {r["name"] for r in roster}
    class_by_name = {r["name"]: r.get("class") for r in roster}
    side_roster = {"Left": sides["left_players"], "Right": sides["right_players"]}

    def alive_at(name: str, ts: int) -> bool:
        death = deaths_by_player.get(name)
        return not (death and death["timestamp_ms"] <= ts)

    def entry(name: str) -> dict[str, Any]:
        return {"player": name, "class": class_by_name.get(name)}

    results: list[dict[str, Any]] = []
    for occurrence, (mark_ts, mark_target) in enumerate(marks, start=1):
        marked_actor = actor_lookup.get(mark_target)
        if not marked_actor or marked_actor["name"] not in roster_names:
            continue
        marked = marked_actor["name"]

        window = [
            (ts, tid)
            for ts, tid in hits
            if 0 <= ts - mark_ts <= ENTOMBED_UNSTABLE_MIASMA_SOAK_WINDOW_MS
        ]
        complete = bool(window)
        hit_ts = window[0][0] if window else mark_ts
        soakers = {
            actor_lookup[tid]["name"]
            for _ts, tid in window
            if tid in actor_lookup and actor_lookup[tid]["name"] in roster_names
        }

        label = _entombed_side_label(sides, marked)
        expected = set(side_roster.get(label, []))
        expected.add(marked)

        missed: list[dict[str, Any]] = []
        dead: list[dict[str, Any]] = []
        for name in sorted(expected - soakers):
            if not alive_at(name, hit_ts):
                dead.append(entry(name))
            elif complete:
                missed.append(entry(name))

        results.append(
            {
                "occurrence": occurrence,
                "side_label": label,
                "timestamp_ms": hit_ts,
                "marked_player": marked,
                "marked_class": class_by_name.get(marked),
                "soaked": [entry(n) for n in sorted(expected & soakers)],
                "missed": missed,
                "dead": dead,
                "complete": complete,
            }
        )
    return sorted(results, key=lambda r: r["timestamp_ms"])


_ENTOMBED_MARK_NAME = {
    ENTOMBED_MARK_OF_ACID_DEBUFF_ID: "Mark of Acid",
    ENTOMBED_MARK_OF_BLOOD_DEBUFF_ID: "Mark of Blood",
}
_ENTOMBED_MARK_SHORT = {
    ENTOMBED_MARK_OF_ACID_DEBUFF_ID: "acid",
    ENTOMBED_MARK_OF_BLOOD_DEBUFF_ID: "blood",
}
_ENTOMBED_OTHER_MARK = {
    ENTOMBED_MARK_OF_ACID_DEBUFF_ID: ENTOMBED_MARK_OF_BLOOD_DEBUFF_ID,
    ENTOMBED_MARK_OF_BLOOD_DEBUFF_ID: ENTOMBED_MARK_OF_ACID_DEBUFF_ID,
}


def _entombed_swap_timestamps(boss_casts: list[dict[str, Any]]) -> list[int]:
    """Sentinel side-swap moments for an Entombed Sentinels pull: each intermission's Vitriolic
    Stasis self-buff coming off (``removebuff``), deduped within
    ``ENTOMBED_INTERMISSION_CLUSTER_MS`` since the two Sentinels drop it a few seconds apart."""
    swap_ts: list[int] = []
    for ts in sorted(
        e["timestamp"]
        for e in boss_casts
        if e.get("ability_name") == ENTOMBED_VITRIOLIC_STASIS_BUFF_NAME
        and e.get("type") == "removebuff"
    ):
        if swap_ts and ts - swap_ts[-1] <= ENTOMBED_INTERMISSION_CLUSTER_MS:
            continue
        swap_ts.append(ts)
    return swap_ts


def _entombed_base_marks(sides: dict[str, list[str]]) -> dict[str, int]:
    """Each on-a-side player's fixed base Mark: Mark of Acid on the Left, Mark of Blood on the
    Right (see ``entombed_sentinels_sides`` for why side is fixed for the whole pull)."""
    base = {name: ENTOMBED_MARK_OF_ACID_DEBUFF_ID for name in sides["left_players"]}
    base.update(
        {name: ENTOMBED_MARK_OF_BLOOD_DEBUFF_ID for name in sides["right_players"]}
    )
    return base


def _entombed_expected_mark(
    base_mark: dict[str, int], swap_ts: list[int], name: str, ts: int
) -> int:
    """Which Mark ``name``'s side owes at ``ts``: their base Mark, flipped once per swap passed."""
    mark = base_mark[name]
    if sum(1 for s in swap_ts if s <= ts) % 2:
        mark = _ENTOMBED_OTHER_MARK[mark]
    return mark


def entombed_sentinels_mark_violations(
    debuffs: list[dict[str, Any]],
    boss_casts: list[dict[str, Any]],
    sides: dict[str, list[str]],
    actor_lookup: dict[int, dict[str, Any]],
    roster: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every wrong-Mark stack a player gained for their side -- a stack of Mark of Acid while
    their side currently owes Mark of Blood, or vice versa -- meaning they stood near the wrong
    Sentinel. Both the first application and every stack gained after it count. Empty for every
    other boss and when `sides` has no split.

    A player's side is frozen for the whole pull (see ``entombed_sentinels_sides``), but which
    Mark that side owes isn't: it flips at each intermission, since the raid holds its ground
    while the two Sentinels swap sides -- read from each Sentinel's own Vitriolic Stasis
    self-buff (``ENTOMBED_VITRIOLIC_STASIS_BUFF_NAME``) coming off, which only happens right as
    the swap does. So a Left player owes Mark of Acid before the first swap, Mark of Blood after
    it, Mark of Acid again after the second, and so on. Events within
    ``ENTOMBED_MARK_SWAP_GRACE_MS`` of a swap are never flagged (see the comment above that
    constant), and consecutive wrong-Mark gains from the same player are merged into one streak
    within ``ENTOMBED_MARK_VIOLATION_CLUSTER_MS`` of each other.

    Returns ``[{player, class, side, wrong_stacks, streaks}]`` sorted by `wrong_stacks`
    descending then `player`. `wrong_stacks` is the total count of wrong-Mark gains across the
    pull. `streaks` is ``[{timestamp_ms, last_timestamp_ms, count, ability_id, ability,
    ability_short, expected_ability_id, expected_ability, expected_short, gains}]`` sorted by
    `timestamp_ms`, each a run of consecutive wrong-Mark gains merged within
    ``ENTOMBED_MARK_VIOLATION_CLUSTER_MS``; `timestamp_ms`/`last_timestamp_ms` are its
    first/last. `ability`/`ability_short` are the wrong Mark that was gained ("Mark of Acid" /
    "acid"); `expected_ability`/`expected_short` are the Mark that was actually owed at the time.
    `gains` is ``[{timestamp_ms, also_correct}]``, one per individual wrong gain; `also_correct`
    is whether the player also picked up a stack of their owed Mark in the same tick (within
    ``ENTOMBED_MARK_TICK_PAIR_MS``) -- False means they gained only the wrong Mark that tick.
    """
    if not (sides["left_players"] or sides["right_players"]):
        return []

    mark_name = _ENTOMBED_MARK_NAME
    mark_short = _ENTOMBED_MARK_SHORT
    swap_ts = _entombed_swap_timestamps(boss_casts)
    class_by_name = {r["name"]: r.get("class") for r in roster}
    base_mark = _entombed_base_marks(sides)

    def expected_mark(name: str, ts: int) -> int:
        return _entombed_expected_mark(base_mark, swap_ts, name, ts)

    def in_grace(ts: int) -> bool:
        return any(0 <= ts - s <= ENTOMBED_MARK_SWAP_GRACE_MS for s in swap_ts)

    # Each wrong-side stack gain shows up as applydebuff (the first application) or
    # applydebuffstack (every stack after it); WCL usually also emits a redundant refreshdebuff
    # at the same millisecond, so events are deduped per (target, Mark, timestamp) to count one
    # per real gain -- an earlier version watched only applydebuff/refreshdebuff and silently
    # dropped every applydebuffstack, undercounting anyone who stayed on the wrong side.
    wrong_by_player: dict[str, list[dict[str, Any]]] = defaultdict(list)
    correct_gain_ts: dict[str, list[int]] = defaultdict(list)
    seen: set[tuple[Any, int, int]] = set()
    for e in debuffs:
        ability_id = e.get("abilityGameID")
        if ability_id not in (
            ENTOMBED_MARK_OF_ACID_DEBUFF_ID,
            ENTOMBED_MARK_OF_BLOOD_DEBUFF_ID,
        ) or e.get("type") not in ("applydebuff", "applydebuffstack", "refreshdebuff"):
            continue
        actor = actor_lookup.get(e.get("targetID"))
        if not actor or actor["name"] not in base_mark:
            continue
        name = actor["name"]
        ts = e["timestamp"]
        key = (e.get("targetID"), ability_id, ts)
        if key in seen:
            continue
        seen.add(key)
        expected = expected_mark(name, ts)
        if ability_id == expected:
            correct_gain_ts[name].append(ts)
            continue
        if in_grace(ts):
            continue
        wrong_by_player[name].append(
            {
                "timestamp_ms": ts,
                "ability_id": ability_id,
                "ability": mark_name[ability_id],
                "ability_short": mark_short[ability_id],
                "expected_ability_id": expected,
                "expected_ability": mark_name[expected],
                "expected_short": mark_short[expected],
            }
        )

    def also_correct(name: str, ts: int) -> bool:
        return any(
            abs(ts - c) <= ENTOMBED_MARK_TICK_PAIR_MS
            for c in correct_gain_ts.get(name, [])
        )

    players: list[dict[str, Any]] = []
    for name, events in wrong_by_player.items():
        events.sort(key=lambda ev: ev["timestamp_ms"])
        streaks: list[dict[str, Any]] = []
        streak: dict[str, Any] | None = None
        for ev in events:
            gain = {
                "timestamp_ms": ev["timestamp_ms"],
                "also_correct": also_correct(name, ev["timestamp_ms"]),
            }
            if (
                streak is not None
                and ev["ability_id"] == streak["ability_id"]
                and ev["timestamp_ms"] - streak["last_timestamp_ms"]
                <= ENTOMBED_MARK_VIOLATION_CLUSTER_MS
            ):
                streak["gains"].append(gain)
                streak["last_timestamp_ms"] = ev["timestamp_ms"]
                streak["count"] += 1
                continue
            if streak is not None:
                streaks.append(streak)
            streak = dict(ev)
            streak["gains"] = [gain]
            streak["last_timestamp_ms"] = ev["timestamp_ms"]
            streak["count"] = 1
        if streak is not None:
            streaks.append(streak)

        players.append(
            {
                "player": name,
                "class": class_by_name.get(name),
                "side": _entombed_side_label(sides, name),
                "wrong_stacks": sum(s["count"] for s in streaks),
                "streaks": streaks,
            }
        )

    return sorted(players, key=lambda p: (-p["wrong_stacks"], p["player"]))


def _entombed_mark_events_by_player(
    debuffs: list[dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    base_mark: dict[str, int],
) -> tuple[
    dict[str, list[tuple[int, int, bool, int]]], dict[str, list[tuple[int, int]]]
]:
    """``(gains_by_player, removes_by_player)`` for every on-a-side player. A gain is
    ``(timestamp, Mark id, is_fresh, stack)`` -- one per ``(Mark, timestamp)``. `stack` is read
    straight from WCL's own ``stack`` field on the event (the resulting count), not by tallying
    events: WCL logs the same stack tick as an ``applydebuffstack`` plus a redundant
    ``refreshdebuff`` a millisecond or two apart, so counting would double it. `is_fresh` is
    True when any event at that moment was an ``applydebuff`` (the Mark going from absent to
    present) rather than a stack/refresh on a still-present one. A remove is
    ``(timestamp, Mark id)``; kept unfiltered so a run's continuity can be tracked."""
    by_key: dict[str, dict[tuple[int, int], tuple[bool, int]]] = defaultdict(dict)
    removes: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for e in debuffs:
        ability_id = e.get("abilityGameID")
        if ability_id not in (
            ENTOMBED_MARK_OF_ACID_DEBUFF_ID,
            ENTOMBED_MARK_OF_BLOOD_DEBUFF_ID,
        ):
            continue
        actor = actor_lookup.get(e.get("targetID"))
        if not actor or actor["name"] not in base_mark:
            continue
        name = actor["name"]
        ts = e["timestamp"]
        etype = e.get("type")
        if etype == "removedebuff":
            removes[name].append((ts, ability_id))
            continue
        if etype not in ("applydebuff", "applydebuffstack", "refreshdebuff"):
            continue
        key = (ts, ability_id)
        prev_fresh, prev_stack = by_key[name].get(key, (False, 1))
        by_key[name][key] = (
            prev_fresh or etype == "applydebuff",
            max(prev_stack, int(e.get("stack") or 1)),
        )

    gains: dict[str, list[tuple[int, int, bool, int]]] = {
        name: sorted(
            (ts, aid, fresh, stack) for (ts, aid), (fresh, stack) in keyed.items()
        )
        for name, keyed in by_key.items()
    }
    return gains, removes


def _entombed_carried_stack_at_swap(
    seq: list[tuple[int, bool, int]],
    rem: list[int],
    swap: int,
    occurrence: int,
    old_mark: int,
) -> dict[str, Any] | None:
    """One ``entombed_sentinels_mark_extensions`` intermission entry, or None when the player's
    old Mark did not carry an unbroken run from before `swap` into a gain after it. `seq` is
    ``(timestamp, is_fresh, stack)`` per gain (stack from WCL's own field), `rem` its
    removedebuff timestamps. A run breaks on a removedebuff or a fresh ``applydebuff`` (the Mark
    had dropped and was reapplied from one stack, an ordinary violation); it continues on a
    reapplied stack of a still-present Mark."""
    run_start: list[int] = []
    start_ts = seq[0][0]
    prev: int | None = None
    for ts, is_fresh, _stack in seq:
        broke = prev is not None and (is_fresh or any(prev < r <= ts for r in rem))
        if prev is None or broke:
            start_ts = ts
        run_start.append(start_ts)
        prev = ts

    post = [i for i, (ts, _f, _s) in enumerate(seq) if ts > swap]
    if not post or run_start[post[0]] >= swap:
        return None
    run_after = [i for i in post if run_start[i] == run_start[post[0]]]
    return {
        "occurrence": occurrence,
        "timestamp_ms": seq[run_after[0]][0],
        "last_timestamp_ms": seq[run_after[-1]][0],
        "count": len(run_after),
        "peak_stack": max(seq[i][2] for i in run_after),
        "ability_id": old_mark,
        "ability": _ENTOMBED_MARK_NAME[old_mark],
        "ability_short": _ENTOMBED_MARK_SHORT[old_mark],
    }


def entombed_sentinels_mark_extensions(
    debuffs: list[dict[str, Any]],
    boss_casts: list[dict[str, Any]],
    sides: dict[str, list[str]],
    actor_lookup: dict[int, dict[str, Any]],
    roster: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every Entombed Sentinels player who carried a pre-intermission Mark past a Sentinel swap
    without it ever dropping off -- a stricter subset of
    ``entombed_sentinels_mark_violations``. When the Sentinels swap, the Mark a side owes flips,
    so a player is meant to let the old Mark expire and pick the new one up from one stack.
    Standing near the old Sentinel after the swap keeps that Mark reapplying (each Sentinel
    pulses its Mark onto everyone nearby ~every 5s), so its stack count carries over from its
    pre-swap peak instead of resetting -- far more damage than a single stray re-applied stack.
    Empty for every other boss and when `sides` has no split.

    A run of a player's Mark counts as continuous until that Mark logs a ``removedebuff`` or the
    player takes a fresh ``applydebuff`` of it (the Mark going from absent to present again --
    that is the ordinary "reapplied from one stack" violation, not an extension); a reapplied
    stack on a still-present Mark keeps the run going. An intermission is flagged for a player
    when they gain the now-wrong (old) Mark after the swap on a run that began before it. There
    is no post-swap grace here (unlike ``entombed_sentinels_mark_violations``): a run that never
    reset is by definition not the game re-marking the raid from scratch.

    Returns ``[{player, class, side, peak_carried_stack, extension_gains, intermissions}]``
    sorted by `peak_carried_stack` then `extension_gains` descending, then `player`.
    `intermissions` is ``[{occurrence (1-based swap index), timestamp_ms, last_timestamp_ms,
    count, peak_stack, ability_id, ability, ability_short}]`` sorted by `timestamp_ms`:
    `timestamp_ms`/`last_timestamp_ms` are the first/last post-swap gain of the carried Mark,
    `count` how many there were, `peak_stack` the highest stack (WCL's own field) the run
    reached from the swap onward (so it includes the count carried in), and `ability*` the old
    Mark. `peak_carried_stack` is the max `peak_stack` across the player's intermissions and
    `extension_gains` the total `count`.
    """
    if not (sides["left_players"] or sides["right_players"]):
        return []

    swap_ts = _entombed_swap_timestamps(boss_casts)
    if not swap_ts:
        return []

    class_by_name = {r["name"]: r.get("class") for r in roster}
    base_mark = _entombed_base_marks(sides)
    gains_by_player, removes_by_player = _entombed_mark_events_by_player(
        debuffs, actor_lookup, base_mark
    )

    players: list[dict[str, Any]] = []
    for name in base_mark:
        gains = sorted(gains_by_player.get(name, []))
        if not gains:
            continue
        removes = sorted(removes_by_player.get(name, []))

        intermissions: list[dict[str, Any]] = []
        for occurrence, swap in enumerate(swap_ts, start=1):
            old_mark = _entombed_expected_mark(base_mark, swap_ts, name, swap - 1)
            seq = [
                (ts, fresh, stack) for ts, aid, fresh, stack in gains if aid == old_mark
            ]
            if not seq:
                continue
            rem = [ts for ts, aid in removes if aid == old_mark]
            entry = _entombed_carried_stack_at_swap(
                seq, rem, swap, occurrence, old_mark
            )
            if entry is not None:
                intermissions.append(entry)

        if not intermissions:
            continue
        players.append(
            {
                "player": name,
                "class": class_by_name.get(name),
                "side": _entombed_side_label(sides, name),
                "peak_carried_stack": max(i["peak_stack"] for i in intermissions),
                "extension_gains": sum(i["count"] for i in intermissions),
                "intermissions": intermissions,
            }
        )

    return sorted(
        players,
        key=lambda p: (-p["peak_carried_stack"], -p["extension_gains"], p["player"]),
    )


def entombed_sentinels_mark_stack_caps(
    debuffs: list[dict[str, Any]],
    boss_casts: list[dict[str, Any]],
    sides: dict[str, list[str]],
    actor_lookup: dict[int, dict[str, Any]],
    roster: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every Entombed Sentinels player whose Mark stack went over its phase ceiling at any
    point -- ``ENTOMBED_MARK_STACK_CAP_OPENER`` before the first Sentinel swap,
    ``ENTOMBED_MARK_STACK_CAP_POST_INTERMISSION`` in every phase after it. Over the ceiling
    means the player sat in a Sentinel's Mark pulse too long. Empty for every other boss and
    when `sides` has no split.

    Stack counts are read straight from WCL's own ``stack`` field on each Mark event, not by
    tallying events (see ``_entombed_mark_events_by_player``). Phase of a gain is the number of
    swaps before it, +1, so phase 1 is the opener.

    Returns ``[{player, class, side, worst_stack, worst_over, breaches}]`` sorted by
    `worst_over` then `worst_stack` descending, then `player`. `breaches` is ``[{phase,
    timestamp_ms, stack, cap, over, ability_id, ability, ability_short}]`` -- the single worst
    (highest-stack) breach per phase, sorted by `phase`; `over` is `stack - cap`. `worst_stack`
    is the highest `stack` across the breaches and `worst_over` the highest `over` -- both
    scoped to the moments the player was actually over a cap, not their all-pull peak (which
    would report a legitimate 17 in a later phase as the headline for a phase-1 breach of 10).
    Only players with at least one breach are returned.
    """
    if not (sides["left_players"] or sides["right_players"]):
        return []

    swap_ts = _entombed_swap_timestamps(boss_casts)
    class_by_name = {r["name"]: r.get("class") for r in roster}
    base_mark = _entombed_base_marks(sides)
    gains_by_player, _removes = _entombed_mark_events_by_player(
        debuffs, actor_lookup, base_mark
    )

    def phase_and_cap(ts: int) -> tuple[int, int]:
        swaps_before = sum(1 for s in swap_ts if s <= ts)
        cap = (
            ENTOMBED_MARK_STACK_CAP_OPENER
            if swaps_before == 0
            else ENTOMBED_MARK_STACK_CAP_POST_INTERMISSION
        )
        return swaps_before + 1, cap

    players: list[dict[str, Any]] = []
    for name in base_mark:
        gains = gains_by_player.get(name, [])
        if not gains:
            continue

        worst_by_phase: dict[int, dict[str, Any]] = {}
        for ts, aid, _is_fresh, stack in gains:
            phase, cap = phase_and_cap(ts)
            if stack <= cap:
                continue
            current = worst_by_phase.get(phase)
            if current is None or stack > current["stack"]:
                worst_by_phase[phase] = {
                    "phase": phase,
                    "timestamp_ms": ts,
                    "stack": stack,
                    "cap": cap,
                    "over": stack - cap,
                    "ability_id": aid,
                    "ability": _ENTOMBED_MARK_NAME[aid],
                    "ability_short": _ENTOMBED_MARK_SHORT[aid],
                }

        if not worst_by_phase:
            continue
        breaches = sorted(worst_by_phase.values(), key=lambda b: b["phase"])
        players.append(
            {
                "player": name,
                "class": class_by_name.get(name),
                "side": _entombed_side_label(sides, name),
                "worst_stack": max(b["stack"] for b in breaches),
                "worst_over": max(b["over"] for b in breaches),
                "breaches": breaches,
            }
        )

    return sorted(
        players, key=lambda p: (-p["worst_over"], -p["worst_stack"], p["player"])
    )


def entombed_sentinels_helical_toxins_numbers(
    debuffs: list[dict[str, Any]],
    damage_taken: list[dict[str, Any]],
    deaths_by_player: dict[str, dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    roster: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every Helical Toxins intermission in an Entombed Sentinels pull, with each player's
    number read from their damage multiplier (see the comment above
    ``ENTOMBED_HELICAL_TOXINS_DEBUFF_ID`` for why the number itself isn't a real WCL stack).
    Empty for every other boss (the debuff id never appears elsewhere) and for a pull with no
    Helical Toxins damage recorded at all (nothing to read a base amount from).

    Returns ``[{occurrence, timestamp_ms, players: [{player, class, number}], unmatched, dead}]``,
    grouped by intermission (applies within `ENTOMBED_HELICAL_TOXINS_ROUND_GAP_MS` of each other
    are the same intermission) and sorted by number then name within each. `unmatched` lists
    anyone who got the debuff but has no matching damage hit to read a number from -- usually
    because they resolved it (see `entombed_sentinels_helical_toxins_collisions`) faster than
    the first periodic tick, confirmed against a real pull: applied and removed 1.95s apart, just
    under the ~2s tick interval, with zero damage hits in between. Can also mean the pull ended
    before their hit landed. `dead` lists roster members who never appear in this intermission at
    all because they were already dead before it started (confirmed against a real pull: two
    players who died a few seconds before an intermission simply never got the debuff that
    round) -- distinct from `unmatched`, which is for players who did get it.
    """
    roster_names = {r["name"] for r in roster}
    class_by_name = {r["name"]: r.get("class") for r in roster}

    hits_by_target: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for e in damage_taken:
        if (
            e.get("abilityGameID") == ENTOMBED_HELICAL_TOXINS_DAMAGE_ID
            and e.get("type") == "damage"
            and e.get("unmitigatedAmount")
        ):
            hits_by_target[e["targetID"]].append(e)
    for target_hits in hits_by_target.values():
        target_hits.sort(key=lambda e: e["timestamp"])

    applies = sorted(
        (e["timestamp"], e["targetID"])
        for e in debuffs
        if e.get("abilityGameID") == ENTOMBED_HELICAL_TOXINS_DEBUFF_ID
        and e.get("type") == "applydebuff"
    )
    removes_by_target: dict[int, list[int]] = defaultdict(list)
    for e in debuffs:
        if (
            e.get("abilityGameID") == ENTOMBED_HELICAL_TOXINS_DEBUFF_ID
            and e.get("type") == "removedebuff"
        ):
            removes_by_target[e["targetID"]].append(e["timestamp"])
    for target_removes in removes_by_target.values():
        target_removes.sort()

    rounds: list[list[tuple[int, int]]] = []
    for apply_ts, target_id in applies:
        if (
            not rounds
            or apply_ts - rounds[-1][-1][0] > ENTOMBED_HELICAL_TOXINS_ROUND_GAP_MS
        ):
            rounds.append([])
        rounds[-1].append((apply_ts, target_id))

    # Each player's number is read from their *first* Helical Toxins hit only -- a later tick in
    # the same application can be a partial, prorated one if the debuff is removed mid-interval
    # (confirmed against real pulls: those partial ticks land at ~75-95% of a full tick's amount,
    # which would misread as one multiplier band lower). The base amount used to convert an
    # unmitigatedAmount into a 1-4 number is derived from that same first-hit set, not every raw
    # hit, for the same reason -- taking the pull's overall minimum would let one of those partial
    # ticks set a too-small base and throw off every other player's reading.
    per_instance: list[tuple[int, int, dict[str, Any] | None]] = []
    for round_applies in rounds:
        for apply_ts, target_id in round_applies:
            remove_ts = next(
                (ts for ts in removes_by_target.get(target_id, []) if ts >= apply_ts),
                None,
            )
            window_end = remove_ts if remove_ts is not None else float("inf")
            first_hit = next(
                (
                    h
                    for h in hits_by_target.get(target_id, [])
                    if apply_ts <= h["timestamp"] <= window_end
                ),
                None,
            )
            per_instance.append((apply_ts, target_id, first_hit))

    first_hit_amounts = [
        hit["unmitigatedAmount"] for _, _, hit in per_instance if hit is not None
    ]
    if not first_hit_amounts:
        return []
    # Prefer a base amount seen on more than one first hit -- guards against a single freak
    # low first hit (e.g. a player who died a tick early) setting the base by itself.
    amount_counts = Counter(first_hit_amounts)
    repeated = [amt for amt, count in amount_counts.items() if count > 1]
    base_amount = min(repeated) if repeated else min(first_hit_amounts)

    def number_for(unmit: float) -> int:
        n = round(unmit / base_amount)
        return max(1, min(n, ENTOMBED_HELICAL_TOXINS_MAX_NUMBER))

    results: list[dict[str, Any]] = []
    instance_idx = 0
    for occurrence, round_applies in enumerate(rounds, start=1):
        players: list[dict[str, Any]] = []
        unmatched: list[dict[str, Any]] = []
        round_start = round_applies[0][0]
        present_names: set[str] = set()
        for _ in round_applies:
            apply_ts, target_id, hit = per_instance[instance_idx]
            instance_idx += 1
            actor = actor_lookup.get(target_id)
            if not actor or actor["name"] not in roster_names:
                continue
            name = actor["name"]
            present_names.add(name)
            if hit is None:
                unmatched.append({"player": name, "class": class_by_name.get(name)})
            else:
                players.append(
                    {
                        "player": name,
                        "class": class_by_name.get(name),
                        "number": number_for(hit["unmitigatedAmount"]),
                    }
                )
        dead = sorted(
            (
                {"player": name, "class": class_by_name.get(name)}
                for name in roster_names - present_names
                if (death := deaths_by_player.get(name))
                and death["timestamp_ms"] <= round_start
            ),
            key=lambda p: p["player"],
        )
        if not (players or unmatched or dead):
            continue
        results.append(
            {
                "occurrence": occurrence,
                "timestamp_ms": round_start,
                "players": sorted(players, key=lambda p: (p["number"], p["player"])),
                "unmatched": sorted(unmatched, key=lambda p: p["player"]),
                "dead": dead,
            }
        )
    return results


def entombed_sentinels_helical_toxins_collisions(
    debuffs: list[dict[str, Any]],
    deaths_by_player: dict[str, dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    roster: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every Helical Toxins collision in an Entombed Sentinels pull, in the order it happened.
    Complements ``entombed_sentinels_helical_toxins_numbers`` (who had what number) with who
    actually paired with whom, and whether it was right -- order matters here, since an early
    wrong pairing can strand a player whose only correct partner just got taken by someone else.

    A collision is read from two players' debuff events landing on the exact same WCL
    timestamp, confirmed against a real pull: a synced ``removedebuff`` on two players who
    never gained a stack is a resolved pair (their numbers summed to 4 and the debuff just
    dropped off); a synced ``applydebuffstack`` on two players is a failed pair (their numbers
    didn't), and either of them can go on to fail again with a *different* partner later in the
    same round -- the shared stack value they jump to together keeps climbing (and the damage
    with it) each time. Once a player has failed at least once this round, a later solo removal
    of theirs is never read as a resolve, even if it happens to land on the same millisecond as
    someone else's -- no recovery-after-failure case has been seen in a real pull, but this
    keeps a coincidental clash from being misread as one.

    Empty for every other boss (the debuff id never appears elsewhere) and for a pull with no
    Helical Toxins debuffs at all.

    Returns ``[{occurrence, collisions: [{timestamp_ms, outcome ("resolved"/"failed"), players:
    [{player, class}], stack}], dead: [{player, class}], stranded: [{player, class}]}]``,
    `collisions` sorted chronologically. `stack` is the shared stack value for a failed
    collision, `None` for a resolved one. `stranded` lists anyone who reached the end of the
    round carrying the debuff without ever landing a synced event with anyone at all -- no
    collision, right or wrong, unlike everyone in `collisions` who at least found *a* partner
    even if the pairing was wrong. `dead` lists roster members who never appear in this round at
    all because they were already dead before it started (see
    ``entombed_sentinels_helical_toxins_numbers`` for the confirmed real-pull case) -- distinct
    from `stranded`, which is for players who did get the debuff.
    """
    roster_names = {r["name"] for r in roster}
    class_by_name = {r["name"]: r.get("class") for r in roster}

    applies = sorted(
        (e["timestamp"], e["targetID"])
        for e in debuffs
        if e.get("abilityGameID") == ENTOMBED_HELICAL_TOXINS_DEBUFF_ID
        and e.get("type") == "applydebuff"
    )
    if not applies:
        return []

    rounds: list[list[tuple[int, int]]] = []
    for apply_ts, target_id in applies:
        if (
            not rounds
            or apply_ts - rounds[-1][-1][0] > ENTOMBED_HELICAL_TOXINS_ROUND_GAP_MS
        ):
            rounds.append([])
        rounds[-1].append((apply_ts, target_id))

    def player_entry(target_id: int) -> dict[str, Any] | None:
        actor = actor_lookup.get(target_id)
        if not actor or actor["name"] not in roster_names:
            return None
        return {"player": actor["name"], "class": class_by_name.get(actor["name"])}

    def cluster_by_time(
        events: list[tuple[int, Any]],
    ) -> list[list[tuple[int, Any]]]:
        """Group (timestamp, payload) pairs into clusters of events within
        `ENTOMBED_HELICAL_TOXINS_COLLISION_SYNC_MS` of their cluster's first member -- two
        players' events for the same real-time collision aren't always logged at the exact
        same millisecond (confirmed against a real pull: two synced applydebuffstack events
        1ms apart, WCL's own per-event ordering jitter, not a real gap in game time).
        """
        clusters: list[list[tuple[int, Any]]] = []
        for ts, payload in sorted(events, key=lambda e: e[0]):
            if (
                not clusters
                or ts - clusters[-1][0][0] > ENTOMBED_HELICAL_TOXINS_COLLISION_SYNC_MS
            ):
                clusters.append([])
            clusters[-1].append((ts, payload))
        return clusters

    # Almost every player carries the debuff in almost every round, so a target id alone can't
    # scope an event to "this round" -- confirmed against a real pull, where filtering only by
    # target id pulled a player's next round's removedebuff into the current round's collisions
    # too. Each (apply_ts, target_id) instance is scoped to its own stack/remove events instead,
    # the same per-instance windowing entombed_sentinels_helical_toxins_numbers uses.
    removes_by_target: dict[int, list[int]] = defaultdict(list)
    stacks_by_target: dict[int, list[tuple[int, int | None]]] = defaultdict(list)
    for e in debuffs:
        if e.get("abilityGameID") != ENTOMBED_HELICAL_TOXINS_DEBUFF_ID:
            continue
        if e.get("type") == "removedebuff":
            removes_by_target[e["targetID"]].append(e["timestamp"])
        elif e.get("type") == "applydebuffstack":
            stacks_by_target[e["targetID"]].append((e["timestamp"], e.get("stack")))
    for target_removes in removes_by_target.values():
        target_removes.sort()
    for target_stacks in stacks_by_target.values():
        target_stacks.sort(key=lambda s: s[0])

    results: list[dict[str, Any]] = []
    for occurrence, round_applies in enumerate(rounds, start=1):
        target_ids = {tid for _, tid in round_applies}
        stack_events: list[tuple[int, Any]] = []
        remove_events: list[tuple[int, Any]] = []
        for apply_ts, target_id in round_applies:
            remove_ts = next(
                (ts for ts in removes_by_target.get(target_id, []) if ts >= apply_ts),
                None,
            )
            window_end = remove_ts if remove_ts is not None else float("inf")
            instance_stacks = [
                (ts, stack)
                for ts, stack in stacks_by_target.get(target_id, [])
                if apply_ts <= ts <= window_end
            ]
            if instance_stacks:
                stack_events.extend(
                    (ts, (target_id, stack)) for ts, stack in instance_stacks
                )
            elif remove_ts is not None:
                remove_events.append((remove_ts, target_id))

        stack_clusters = cluster_by_time(stack_events)
        remove_clusters = cluster_by_time(remove_events)

        collisions: list[dict[str, Any]] = []
        matched_targets: set[int] = set()

        for cluster in stack_clusters:
            entries = [payload for _ts, payload in cluster]
            players = [p for p in (player_entry(tid) for tid, _stack in entries) if p]
            if len(players) < 2:
                continue
            matched_targets.update(tid for tid, _stack in entries)
            stack_values = {stack for _tid, stack in entries}
            collisions.append(
                {
                    "timestamp_ms": cluster[0][0],
                    "outcome": "failed",
                    "players": sorted(players, key=lambda p: p["player"]),
                    "stack": stack_values.pop() if len(stack_values) == 1 else None,
                }
            )
        for cluster in remove_clusters:
            target_ids_at_ts = [tid for _ts, tid in cluster]
            players = [p for p in (player_entry(tid) for tid in target_ids_at_ts) if p]
            if len(players) < 2:
                continue
            matched_targets.update(target_ids_at_ts)
            collisions.append(
                {
                    "timestamp_ms": cluster[0][0],
                    "outcome": "resolved",
                    "players": sorted(players, key=lambda p: p["player"]),
                    "stack": None,
                }
            )
        collisions.sort(key=lambda c: c["timestamp_ms"])

        stranded = sorted(
            (
                p
                for p in (
                    player_entry(tid)
                    for tid in target_ids
                    if tid not in matched_targets
                )
                if p
            ),
            key=lambda p: p["player"],
        )

        round_start = round_applies[0][0]
        present_names = {p["player"] for tid in target_ids if (p := player_entry(tid))}
        dead = sorted(
            (
                {"player": name, "class": class_by_name.get(name)}
                for name in roster_names - present_names
                if (death := deaths_by_player.get(name))
                and death["timestamp_ms"] <= round_start
            ),
            key=lambda p: p["player"],
        )

        if not (collisions or stranded or dead):
            continue
        results.append(
            {
                "occurrence": occurrence,
                "collisions": collisions,
                "dead": dead,
                "stranded": stranded,
            }
        )
    return results


def entombed_sentinels_shifting_protovenom_pairs(
    debuffs: list[dict[str, Any]],
    sides: dict[str, list[str]],
    actor_lookup: dict[int, dict[str, Any]],
    roster: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every Shifting Protovenom pair-clear in an Entombed Sentinels pull, per wave (not a real
    boss intermission -- this mechanic's own marking cadence, confirmed against a real pull to
    fire more often than the Sentinels' own side-swap). Mythic-only (see the comment above
    ``ENTOMBED_SHIFTING_PROTOVENOM_DEBUFF_ID``): empty for every other difficulty and boss, since
    the debuff id never appears elsewhere.

    Unlike Helical Toxins this debuff never re-stacks or expires on its own -- it's read purely
    from synced ``removedebuff`` events (same real-time-jitter clustering as
    ``entombed_sentinels_helical_toxins_collisions``), since two players clearing together is the
    only way it ever drops. `sides` (from ``entombed_sentinels_sides``) splits a same-millisecond
    cluster of *more than 2* players by side before pairing: confirmed against a real pull that
    two genuinely separate same-side pairs can clear at the exact same tick (all 4 players
    landing in one raw timestamp cluster), which side alone can tell apart.

    A clean cluster of exactly 2 is trusted as a pair regardless of side, since marking isn't
    always a clean 4-per-side split -- confirmed against a real pull that a player can rarely get
    marked with the other side's circle by mistake (5 on one side, 3 on the other, instead of the
    usual 4/4). When that happens the pair is attributed to whichever side was short a partner
    that round (`minority_side` below), and the player who's actually from the other, majority
    side is flagged with their own true side (`stray_side` in their entry) rather than silently
    relabelled -- so the mistake stays visible instead of being smoothed over.

    See ``entombed_sentinels_protovenom_eruptions`` for the separate, unrelated punishment (a
    marked player getting too close to an unmarked one).

    Returns ``[{occurrence, pairs: [{timestamp_ms, side ("Left"/"Right"/None), players:
    [{player, class, stray_side (optional)}]}], unresolved: [{player, class}]}]``, `pairs` sorted
    chronologically. `unresolved` lists anyone still marked when the pull ended without ever
    clearing -- confirmed against a real pull that this mechanic has no expiry, so it should only
    ever be non-empty on a wipe mid-wave.
    """
    roster_names = {r["name"] for r in roster}
    class_by_name = {r["name"]: r.get("class") for r in roster}
    side_by_name = {name: "Left" for name in sides.get("left_players", [])}
    side_by_name.update({name: "Right" for name in sides.get("right_players", [])})

    applies = sorted(
        (e["timestamp"], e["targetID"])
        for e in debuffs
        if e.get("abilityGameID") == ENTOMBED_SHIFTING_PROTOVENOM_DEBUFF_ID
        and e.get("type") == "applydebuff"
    )
    if not applies:
        return []

    rounds: list[list[tuple[int, int]]] = []
    for apply_ts, target_id in applies:
        if (
            not rounds
            or apply_ts - rounds[-1][-1][0] > ENTOMBED_PROTOVENOM_ROUND_GAP_MS
        ):
            rounds.append([])
        rounds[-1].append((apply_ts, target_id))

    removes_by_target: dict[int, list[int]] = defaultdict(list)
    for e in debuffs:
        if (
            e.get("abilityGameID") == ENTOMBED_SHIFTING_PROTOVENOM_DEBUFF_ID
            and e.get("type") == "removedebuff"
        ):
            removes_by_target[e["targetID"]].append(e["timestamp"])
    for target_removes in removes_by_target.values():
        target_removes.sort()

    def player_entry(target_id: int) -> dict[str, Any] | None:
        actor = actor_lookup.get(target_id)
        if not actor or actor["name"] not in roster_names:
            return None
        return {"player": actor["name"], "class": class_by_name.get(actor["name"])}

    def side_of(target_id: int) -> str | None:
        actor = actor_lookup.get(target_id)
        return side_by_name.get(actor["name"]) if actor else None

    def cluster_by_time(events: list[tuple[int, int]]) -> list[list[tuple[int, int]]]:
        clusters: list[list[tuple[int, int]]] = []
        for ts, tid in sorted(events, key=lambda e: e[0]):
            if not clusters or ts - clusters[-1][0][0] > ENTOMBED_PROTOVENOM_SYNC_MS:
                clusters.append([])
            clusters[-1].append((ts, tid))
        return clusters

    results: list[dict[str, Any]] = []
    for occurrence, round_applies in enumerate(rounds, start=1):
        target_ids = {tid for _, tid in round_applies}
        # Marking is usually a clean 4-per-side split, but a player can rarely get marked with
        # the other side's circle by mistake (confirmed against a real pull: 5 marked on one
        # side, 3 on the other). When that happens, one of the majority side's 5 has to pair
        # with the minority side's leftover partner to still form two clean pairs on each side
        # -- `minority_side` is who that leftover pairing functionally belongs to.
        left_count = sum(1 for tid in target_ids if side_of(tid) == "Left")
        right_count = sum(1 for tid in target_ids if side_of(tid) == "Right")
        minority_side = None
        if left_count and right_count and left_count != right_count:
            minority_side = "Left" if left_count < right_count else "Right"
        majority_side = (
            ("Right" if minority_side == "Left" else "Left") if minority_side else None
        )

        remove_events: list[tuple[int, int]] = []
        for apply_ts, target_id in round_applies:
            remove_ts = next(
                (ts for ts in removes_by_target.get(target_id, []) if ts >= apply_ts),
                None,
            )
            if remove_ts is not None:
                remove_events.append((remove_ts, target_id))

        pairs: list[dict[str, Any]] = []
        matched: set[int] = set()
        for cluster in cluster_by_time(remove_events):
            target_ids_at_ts = [tid for _ts, tid in cluster]
            if len(target_ids_at_ts) > 2:
                # More than one real pair landed on the same tick -- side is the only way to
                # tell them apart (confirmed against a real pull: two separate same-side pairs
                # clearing at the exact same millisecond, all 4 players in one raw cluster).
                by_side: dict[str | None, list[int]] = defaultdict(list)
                for tid in target_ids_at_ts:
                    by_side[side_of(tid)].append(tid)
                subgroups = [
                    (side_label, ids, set()) for side_label, ids in by_side.items()
                ]
            else:
                # A clean 2-player cluster is trusted as a pair even if the two are on
                # different sides -- confirmed against a real pull that the last pair left
                # over across both sides can legitimately clear together, so "same side" isn't
                # an invariant to force here the way it's needed to split a bigger merge above.
                # If this round had a minority side, the pair is attributed to it (that's who
                # needed the extra partner), and whichever player is actually from the majority
                # side is flagged as a stray -- their own true side is kept alongside them.
                cluster_sides = {side_of(tid) for tid in target_ids_at_ts}
                if len(cluster_sides) == 1:
                    subgroups = [(cluster_sides.pop(), target_ids_at_ts, set())]
                elif minority_side:
                    strays = {
                        tid for tid in target_ids_at_ts if side_of(tid) == majority_side
                    }
                    subgroups = [(minority_side, target_ids_at_ts, strays)]
                else:
                    subgroups = [(None, target_ids_at_ts, set())]

            for side_label, side_target_ids, stray_ids in subgroups:
                players = []
                for tid in side_target_ids:
                    entry = player_entry(tid)
                    if entry is None:
                        continue
                    if tid in stray_ids:
                        entry = {**entry, "stray_side": side_of(tid)}
                    players.append(entry)
                if not players:
                    continue
                matched.update(side_target_ids)
                pairs.append(
                    {
                        "timestamp_ms": cluster[0][0],
                        "side": side_label,
                        "players": sorted(players, key=lambda p: p["player"]),
                    }
                )
        pairs.sort(key=lambda p: p["timestamp_ms"])

        unresolved = sorted(
            (
                p
                for p in (player_entry(tid) for tid in target_ids if tid not in matched)
                if p
            ),
            key=lambda p: p["player"],
        )

        if not (pairs or unresolved):
            continue
        results.append(
            {
                "occurrence": occurrence,
                "pairs": pairs,
                "unresolved": unresolved,
            }
        )
    return results


def entombed_sentinels_protovenom_eruptions(
    debuffs: list[dict[str, Any]],
    damage_taken: list[dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    roster: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every Protovenom Eruption in an Entombed Sentinels pull -- a marked Shifting Protovenom
    player getting too close to an unmarked one -- with who was carrying the debuff at the
    moment it happened. Mythic-only, empty for every other difficulty and boss. Unrelated to
    whether the offending player goes on to clear correctly (see
    ``entombed_sentinels_shifting_protovenom_pairs``); this is a separate mistake, not a
    consequence of failing to pair.

    Every Protovenom Eruption damage hit is grouped with the others landing on (almost) the same
    WCL timestamp -- same real-time-jitter clustering as the collision detection above -- since
    it's a single AoE blast hitting everyone nearby at once. Whichever of those players was still
    carrying the Shifting Protovenom debuff at that instant is the offender who caused it; anyone
    else caught in the blast (confirmed against a real pull: players who never had the debuff at
    all that intermission) is a bystander.

    Returns ``[{timestamp_ms, offenders: [{player, class}], victims: [{player, class}]}]``,
    sorted chronologically across the whole pull (not split by intermission, since only the
    offender's own marked window matters, not which round happened to be running).
    """
    roster_names = {r["name"] for r in roster}
    class_by_name = {r["name"]: r.get("class") for r in roster}

    applies = sorted(
        (e["timestamp"], e["targetID"])
        for e in debuffs
        if e.get("abilityGameID") == ENTOMBED_SHIFTING_PROTOVENOM_DEBUFF_ID
        and e.get("type") == "applydebuff"
    )
    hits = [
        (e["timestamp"], e["targetID"])
        for e in damage_taken
        if e.get("abilityGameID") == ENTOMBED_PROTOVENOM_ERUPTION_DAMAGE_ID
        and e.get("type") == "damage"
    ]
    if not applies or not hits:
        return []

    removes_by_target: dict[int, list[int]] = defaultdict(list)
    for e in debuffs:
        if (
            e.get("abilityGameID") == ENTOMBED_SHIFTING_PROTOVENOM_DEBUFF_ID
            and e.get("type") == "removedebuff"
        ):
            removes_by_target[e["targetID"]].append(e["timestamp"])
    for target_removes in removes_by_target.values():
        target_removes.sort()

    # Every marked window a target ever carried the debuff for, across the whole pull -- an
    # eruption is read against real-time marked status, not scoped to one intermission.
    marked_windows: dict[int, list[tuple[int, float]]] = defaultdict(list)
    for apply_ts, target_id in applies:
        remove_ts = next(
            (ts for ts in removes_by_target.get(target_id, []) if ts >= apply_ts),
            None,
        )
        marked_windows[target_id].append(
            (apply_ts, remove_ts if remove_ts is not None else float("inf"))
        )

    def is_marked(target_id: int, ts: int) -> bool:
        return any(
            start <= ts <= end for start, end in marked_windows.get(target_id, [])
        )

    def player_entry(target_id: int) -> dict[str, Any] | None:
        actor = actor_lookup.get(target_id)
        if not actor or actor["name"] not in roster_names:
            return None
        return {"player": actor["name"], "class": class_by_name.get(actor["name"])}

    clusters: list[list[tuple[int, int]]] = []
    for ts, target_id in sorted(hits, key=lambda h: h[0]):
        if not clusters or ts - clusters[-1][0][0] > ENTOMBED_PROTOVENOM_SYNC_MS:
            clusters.append([])
        clusters[-1].append((ts, target_id))

    results: list[dict[str, Any]] = []
    for cluster in clusters:
        ts = cluster[0][0]
        offenders: list[dict[str, Any]] = []
        victims: list[dict[str, Any]] = []
        for _ts, target_id in cluster:
            entry = player_entry(target_id)
            if entry is None:
                continue
            (offenders if is_marked(target_id, ts) else victims).append(entry)
        if not (offenders or victims):
            continue
        results.append(
            {
                "timestamp_ms": ts,
                "offenders": sorted(offenders, key=lambda p: p["player"]),
                "victims": sorted(victims, key=lambda p: p["player"]),
            }
        )
    return results


# The Lost Explorers-specific: Mighty Thud hits the raid three times in quick succession, and
# unlike Twin Fangs' Group Soak (which splits the raid into a different subgroup each wave) every
# wave here expects the whole roster to take the hit -- standing outside is a mistake, not a
# strategy. Hardcoded rather than officer-configurable via BossFlaggedAbility, same reasoning as
# Group Soak above.
LOST_EXPLORERS_MIGHTY_THUD_DAMAGE_ABILITY_ID = 1300237
# Confirmed against a real ingested pull (fight 1648, "The Lost Explorers"): hits landing on the
# same wave are 0-32ms apart, the next wave of the same occurrence follows 1887-2053ms later, and
# separate occurrences of the mechanic are 20000ms+ apart. Set comfortably above the observed
# intra-wave gap, comfortably below the ~1.9s gap to the next wave.
LOST_EXPLORERS_MIGHTY_THUD_WAVE_WINDOW_MS = 500


def lost_explorers_mighty_thud_soaks(
    damage_taken: list[dict[str, Any]],
    deaths_by_player: dict[str, dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    roster: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every occurrence of The Lost Explorers' Mighty Thud, grouped into three-wave sets (the
    ability firing three times in quick succession). Empty for every boss but The Lost Explorers,
    since LOST_EXPLORERS_MIGHTY_THUD_DAMAGE_ABILITY_ID never appears elsewhere.

    Unlike Twin Fangs' Group Soak (see ``group_soak_sequences``), every wave here expects the
    whole roster to take the hit rather than a different subgroup each time, so each wave is
    reconciled against the full roster on its own: ``soaked`` (hit), ``missed`` (alive but not
    hit -- a real mistake), and ``dead`` (already dead when the wave landed, via
    deaths_by_player keyed by player name, so a wipe/earlier death doesn't read as a missed soak).

    Damage events within LOST_EXPLORERS_MIGHTY_THUD_WAVE_WINDOW_MS of each other are one wave;
    every three consecutive waves are one occurrence (a wipe mid-mechanic can leave a trailing
    occurrence with fewer than three).

    Returns ``[{occurrence, start_timestamp_ms, waves: [{wave_number, timestamp_ms, soaked,
    missed, dead}]}]``.
    """
    events = [
        e
        for e in damage_taken
        if e.get("abilityGameID") == LOST_EXPLORERS_MIGHTY_THUD_DAMAGE_ABILITY_ID
        and e.get("type") == "damage"
    ]
    if not events:
        return []
    events = sorted(events, key=lambda e: e["timestamp"])

    waves: list[list[dict[str, Any]]] = []
    for event in events:
        if (
            waves
            and event["timestamp"] - waves[-1][-1]["timestamp"]
            <= LOST_EXPLORERS_MIGHTY_THUD_WAVE_WINDOW_MS
        ):
            waves[-1].append(event)
        else:
            waves.append([event])

    class_by_name = {r["name"]: r.get("class") for r in roster}

    def entry(name: str) -> dict[str, Any]:
        return {"player": name, "class": class_by_name.get(name)}

    wave_summaries: list[dict[str, Any]] = []
    for wave_events in waves:
        timestamp_ms = wave_events[0]["timestamp"]
        soaked_names = {
            actor_lookup[e["targetID"]]["name"]
            for e in wave_events
            if e["targetID"] in actor_lookup
            and actor_lookup[e["targetID"]]["name"] in class_by_name
        }
        not_soaked = [r["name"] for r in roster if r["name"] not in soaked_names]
        missed: list[dict[str, Any]] = []
        dead: list[dict[str, Any]] = []
        for name in sorted(not_soaked):
            death = deaths_by_player.get(name)
            if death and death["timestamp_ms"] <= timestamp_ms:
                dead.append(entry(name))
            else:
                missed.append(entry(name))
        wave_summaries.append(
            {
                "timestamp_ms": timestamp_ms,
                "soaked": [entry(n) for n in sorted(soaked_names)],
                "missed": missed,
                "dead": dead,
            }
        )

    occurrences: list[dict[str, Any]] = []
    for i in range(0, len(wave_summaries), 3):
        chunk = wave_summaries[i : i + 3]
        for wave_number, wave in enumerate(chunk, start=1):
            wave["wave_number"] = wave_number
        occurrences.append(
            {
                "occurrence": i // 3 + 1,
                "start_timestamp_ms": chunk[0]["timestamp_ms"],
                "waves": chunk,
            }
        )
    return occurrences


# Sszorak-specific: Mutilate is one of a handful of boss abilities cast in a random order each
# pull, and unlike the others it splits the raid into two groups that get hit (and marked with a
# Mutilated Gash debuff) one after the other -- everyone should land in one of the two waves, same
# "did the raid cover the whole roster across N waves" reconciliation as Twin Fangs' Group Soak,
# just two waves instead of three. Unlike Group Soak the two waves are never a fixed raid-wide
# split -- who lands in wave 1 vs wave 2 reshuffles every occurrence (confirmed against real
# pulls).
SSZORAK_MUTILATE_DAMAGE_ABILITY_ID = 1285999
# Confirmed against real ingested pulls (fights 1350/1351/1352/1905, "Sszorak"): hits landing on
# the same wave are 0-21ms apart, the second wave of the same occurrence follows 3970-12500ms
# later, and the mechanic always fires an even number of waves with no ambiguity about where one
# occurrence ends and the next begins -- so occurrences are simply chunked two waves at a time,
# the same convention group_soak_sequences uses for its three-wave sets.
SSZORAK_MUTILATE_WAVE_WINDOW_MS = 500


def sszorak_mutilate_soaks(
    damage_taken: list[dict[str, Any]],
    deaths_by_player: dict[str, dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    roster: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every occurrence of Sszorak's Mutilate, grouped into two-wave sets (the ability hitting one
    group of the raid, then a different group a few seconds later). Empty for every boss but
    Sszorak, since SSZORAK_MUTILATE_DAMAGE_ABILITY_ID never appears elsewhere.

    Same reconciliation as Twin Fangs' Group Soak (``group_soak_sequences``), just two waves
    instead of three: each occurrence carries `missed_entirely` (roster members hit by neither
    wave despite being alive when the occurrence began -- a real assignment miss) and `dead`
    (roster members hit by neither wave because they were already dead, via deaths_by_player keyed
    by player name, so a wipe/earlier death doesn't read as a wrong-group assignment).

    Damage events within SSZORAK_MUTILATE_WAVE_WINDOW_MS of each other are one wave; every two
    consecutive waves are one occurrence (a wipe mid-mechanic can leave a trailing occurrence with
    just one wave).
    """
    events = [
        e
        for e in damage_taken
        if e.get("abilityGameID") == SSZORAK_MUTILATE_DAMAGE_ABILITY_ID
        and e.get("type") == "damage"
    ]
    if not events:
        return []
    events = sorted(events, key=lambda e: e["timestamp"])

    waves: list[list[dict[str, Any]]] = []
    for event in events:
        if (
            waves
            and event["timestamp"] - waves[-1][-1]["timestamp"]
            <= SSZORAK_MUTILATE_WAVE_WINDOW_MS
        ):
            waves[-1].append(event)
        else:
            waves.append([event])

    wave_summaries = []
    for wave_events in waves:
        soaked_ids = {e["targetID"] for e in wave_events}
        soaked = sorted(
            (
                {
                    "player": actor_lookup[tid]["name"],
                    "class": actor_lookup[tid].get("class"),
                }
                for tid in soaked_ids
                if tid in actor_lookup
            ),
            key=lambda p: p["player"],
        )
        timestamp_ms = wave_events[0]["timestamp"]
        wave_summaries.append({"timestamp_ms": timestamp_ms, "soaked": soaked})

    occurrences = []
    for i in range(0, len(wave_summaries), 2):
        chunk = wave_summaries[i : i + 2]
        for wave_number, wave in enumerate(chunk, start=1):
            wave["wave_number"] = wave_number
        first_ts = chunk[0]["timestamp_ms"]
        soaked_anywhere = {p["player"] for wave in chunk for p in wave["soaked"]}
        not_soaked = [r for r in roster if r["name"] not in soaked_anywhere]
        missed_entirely = sorted(
            (
                {"player": r["name"], "class": r["class"]}
                for r in not_soaked
                if not (
                    r["name"] in deaths_by_player
                    and deaths_by_player[r["name"]]["timestamp_ms"] <= first_ts
                )
            ),
            key=lambda p: p["player"],
        )
        dead = sorted(
            (
                {"player": r["name"], "class": r["class"]}
                for r in not_soaked
                if r["name"] in deaths_by_player
                and deaths_by_player[r["name"]]["timestamp_ms"] <= first_ts
            ),
            key=lambda p: p["player"],
        )
        occurrences.append(
            {
                "occurrence": i // 2 + 1,
                "start_timestamp_ms": first_ts,
                "waves": chunk,
                "missed_entirely": missed_entirely,
                "dead": dead,
            }
        )
    return occurrences


# Officer-facing summaries of every hardcoded (non-BossFlaggedAbility-configurable) boss
# mechanic implemented above, keyed by boss name lowercased for a case-insensitive match against
# Boss.name -- same matching convention as _fight_view_context's boss lookup in
# web/routers/logs.py. Surfaced read-only on that boss's /settings/ edit page so officers can see
# what's being auto-detected for a boss without reading this module. Kept next to the logic it
# describes so the two can't drift apart.
CUSTOM_BOSS_LOGIC: dict[str, list[dict[str, str]]] = {
    "the coiled altar": [
        {
            "title": "Mind Control death labels",
            "description": (
                "A death with no real killing ability (Fall damage, or nothing at all) while "
                "Mind Control was active on that player, or had fallen off within the last few "
                'seconds, is relabeled "Mind Control (jumped off the platform)" wherever the '
                "death is shown (Summary/Details/Player), instead of reading as an unexplained "
                "death."
            ),
        },
        {
            "title": "Gravebound death notes",
            "description": (
                "Gravebound detonates on a targeted player, spawning 3 ghosts (for anyone "
                "caught in the blast, including the target) that must be picked up to clear a "
                "stack each; whatever's left uncollected when the debuff runs out deals a "
                "penalty hit. A death to that hit shows \"(didn't collect all their ghosts in "
                'time)" wherever the death is shown (Summary/Details/Player), but only for the '
                "player whose own Gravebound it was -- a bystander killed by standing too close "
                "to someone else's explosion isn't flagged."
            ),
        },
        {
            "title": "Guillotine group soak",
            "description": (
                "Guillotine (Grim Guillotine in the last phase) hits the raid, splitting its "
                "damage across whoever it lands on -- survivable if it lands on at least 5 "
                "people, since the raid alternates two groups intercepting it each time it "
                "fires. Every occurrence shows who was in the soak, split into the two "
                "alternating groups' own columns; a full list of anyone who never soaked all "
                "pull is shown once there have been at least two occurrences (with only one, "
                "the group that hasn't had a turn yet would otherwise show as a false miss). "
                "Being hit also applies a same-named debuff that lingers well after the hit -- "
                "getting hit again before it falls off is always fatal even in an "
                "otherwise-properly-split occurrence, and is called out separately from a plain "
                "soak death. If fewer than 5 intercept it, the split isn't enough and everyone "
                "else additionally takes an unsplit hit from Execution (Grim Execution in the "
                "last phase) -- a death to Execution/Grim Execution shows who was in that "
                "too-small soaking group, and a death to Guillotine/Grim Guillotine itself shows "
                "who else was soaking alongside them. Shown on the Mechanics tab."
            ),
        },
        {
            "title": "Wail of Terror interrupts",
            "description": (
                "Every successful interrupt of Wail of Terror: who kicked it, with what, and "
                "how far into the cast it landed. WCL's own data has no way to measure a full "
                'cast duration for this spell, so this shows elapsed time ("kicked after Xs") '
                "rather than time remaining. Shown on the Mechanics tab."
            ),
        },
        {
            "title": "Unnerving Fixation ghosts not caught by the frontal",
            "description": (
                "Unnerving Fixation spawns a ghost that chases whoever it's applied to; the "
                "Sever/Soul Sever/Blighted Sever frontal clears it for everyone it catches at "
                "once if the ghost is standing in its arc, detected as a cluster of "
                "simultaneous removals rather than a hardcoded spell match. Anyone whose "
                'Fixation falls off outside that cluster is flagged as either "mind_controlled" '
                "(their ghost actually reached them, confirmed by a Mind Control application "
                'landing at the same moment) or "not_cleared" (it simply ran its own course). '
                "A Fixation ending because its player died to a Mythic ghost collision isn't "
                "flagged here (see Ghost collisions). Shown on the Mechanics tab."
            ),
        },
        {
            "title": "Ghost collisions (Mythic)",
            "description": (
                "On Mythic, two Unnerving Fixation ghosts touching each other apply Malevolent "
                "Resonance to both ghosts' targets, wherever they're standing, usually fatal. "
                "Grouped per collision by which ghost each hit player was fixated by: one line "
                "per ghost, listing everyone it hit in turn, since a ghost whose target dies "
                "re-fixates someone new and two collided ghosts stay stacked, so the collision "
                "keeps chaining onto each new target. Shown on the Mechanics tab; a death to it "
                "notes who else was hit by the same collision (or which earlier collision's "
                "stacked ghosts it came from) wherever the death is shown. A ghost only moves "
                "while its player isn't looking at it, and WCL only logs a ghost's position at "
                "spawn, so each collision also names the likely mover: the player whose facing "
                "turned furthest from their own ghost's spawn point in the 3s before (anyone "
                "else past 45 degrees is flagged too)."
            ),
        },
    ],
    "midnight falls": [
        {
            "title": "Dawn Crystal violations",
            "description": (
                "Flags anyone hit by Heaven's Glaives, Dark Quasar, Starsplinter, or "
                'Criticality while holding a Dawn Crystal (the self-applied "Glimmering" '
                "debuff) -- getting hit while holding one spawns a soak orb, a mistake "
                "regardless of who it lands on. Shown on the Mechanics tab."
            ),
        },
    ],
    "ula'tek": [
        {
            "title": "Ula'tek egg violations",
            "description": (
                "Flags anyone hit by Caustic Waves while marked with the boss-applied "
                '"Malignant Shell" debuff ("Noxious Shell" on Mythic; carrying an egg): the hit both pops the egg and '
                "spawns an add. Shown on the Mechanics tab."
            ),
        },
        {
            "title": "Caustic Waves hits",
            "description": (
                "A per-raider count of every Caustic Waves hit, whether or not the player was "
                "carrying an egg (the egg-carry subset is flagged separately as 'Ula'tek egg "
                "violations'). A continuous stand-in counts once, not once per tick. Covers the "
                "full roster, players never hit shown at 0, hidden entirely on a pull where "
                "nobody was hit. Shown on the Mechanics tab."
            ),
        },
        {
            "title": "Egg pickups",
            "description": (
                "Eggs are an everyone-helps mechanic, not an assignment. The intermission is "
                "the one egg-debuff wave where the raid physically splits into its two "
                "teams (detected as the carriers' pickup positions separating into two blobs); "
                "it shows each team's carriers with pickup and deposit counts, and who on each "
                "team grabbed none. Every other egg pickup -- the targeted use and "
                "any mass wave that didn't split -- is counted per raider as 'outside "
                "intermission'. Both counts also roll up per raider on the report summary page. "
                "The split itself is the raid roster for Team 1 / Team 2, and the same names "
                "are used on the tether and Spectral Coils views; Team 1 is the side that "
                "breaks its Grasping Fangs tethers first (first Spectral Coils slam if there's "
                "no clean tether). A player sent to the wrong side one night just shows as the "
                "wrong team where it doesn't match. No pass/fail. Shown on the Mechanics tab."
            ),
        },
        {
            "title": "Spectral Coils tail soaks",
            "description": (
                "The Gore Rattle tail soak fires two Spectral Coils slams a few seconds apart; "
                "half the raid soaks the first, half the second, and the raid-wide hit scales "
                "down with how many were inside. Soakers are read from the Soul Constrictor "
                "debuff applied at each slam (it lasts 6s and outlasts the gap to the next slam, "
                "so who currently holds it can't tell the groups apart). Spectral Coils hits the "
                "whole raid, so every living raider is meant to soak one slam of the pair: each "
                "pair shows who soaked each slam, who was alive but soaked neither, and who was "
                "already dead, reconciling to the full roster. Shown on the Mechanics tab."
            ),
        },
        {
            "title": "Serpent's Bite leech soaks",
            "description": (
                "In the last phase Ula'tek's Serpent's Bite marks three players at once and a "
                "leech pool forms under each; the rest of the raid splits into three groups, one "
                "per pool, sharing its damage down. There is no debuff on the soakers, so soaking "
                "is counted in leech ticks (about one a second), and which pool a soaker stood in "
                "is read from position at each tick (nearest of the three marked players). Every "
                "occurrence shows the three pools side by side: the marked player, then their "
                "soakers with tick and damage counts, plus anyone alive who took no leech tick "
                "and anyone already dead, reconciling to the full roster. Shown on the Mechanics "
                "tab."
            ),
        },
        {
            "title": "Grasping Fangs tethers",
            "description": (
                "Two Doomscale Wardens each tether three players with Grasping Fangs; breaking "
                "a tether removes it and adds a raid-wide stack of the Blight Vein DoT, which "
                "falls off the whole raid together a few seconds after its last stack. A "
                "per-occurrence timeline shows the two sides' tethered players (or one group "
                "when the Wardens cast together and the log can't split them), then each break "
                "in order with how long after the tether spawned it happened, the gap since the "
                "previous break, how soon after Blight Vein dropped, and the resulting Blight "
                "Vein stack. Timing only, no pass/fail. Shown on the Mechanics tab."
            ),
        },
        {
            "title": "Venomous Heart burns",
            "description": (
                "Each burn phase (Ula'tek casts Rage of the Shackled, which spawns a Venomous "
                "Heart add that takes increased damage) shows a per-raider cast count for the "
                "~20s the Heart is up, split by target: casts on the Heart itself (the "
                "single-target the raid is meant to switch to), casts left on Ula'tek's body, "
                "heals/externals on a raider, other adds, and untargeted (ground-targeted AoE "
                "and self cooldowns share one bucket, since WCL cast data can't tell them "
                "apart). Each row expands to the individual casts; a raider who cast nothing "
                'reads as "dead" or "no casts" depending on whether they were alive. Shown '
                "on the Mechanics tab."
            ),
        },
    ],
    "the twin fangs": [
        {
            "title": "Group Soak",
            "description": (
                "Group Soak hits the raid three times in quick succession, a different "
                "subgroup each wave -- soaking it twice kills that raider. Waves are grouped "
                "into three-wave occurrences showing who soaked which wave, who missed all "
                "three (a real assignment miss), and who was already dead. Shown on the "
                "Mechanics tab. A death actually caused by Group Soak additionally shows, "
                "wherever that death is shown (Summary/Details/Player), which wave killed "
                "them and who else soaked it alongside them."
            ),
        },
        {
            "title": "Eternal Venom violations",
            "description": (
                "The Eternal Venom stack-up debuff has no dedicated hit signature of its own "
                "-- every stack gain is matched against a nearby cause (an orb soak, an "
                "unsoaked orb exploding onto everyone alive, an orb landing on someone as it "
                "spawns, the snake-spawn AoE, an untargeted Corrosive Spit, a Vile Flood hit "
                "the player wasn't immune to) and whatever's left over is classed as a "
                '"wave" hit if the player had an active Stir the Depths debuff (the marker a '
                "player carries while being actively pushed by a wave), otherwise as an "
                "unknown cause. Orb soaks, the snake AoE and a targeted Corrosive Spit are "
                "always expected and never flagged; everything else is a mistake. Staying "
                'inside a wave through more than one push without the debuff falling off ("riding" '
                'it) is flagged as "(rode it)" on the second and any later stack from the same '
                "push. Grouped per player, most-hits-first, each player's total additionally "
                'broken down by kind ("wave" / "orb spawn" / "add line" for an untargeted '
                'Corrosive Spit / "intermission beam" for a Vile Flood hit / "unknown '
                'cause"). Shown on the Mechanics tab.'
            ),
        },
        {
            "title": "Caustic Globule soak waves",
            "description": (
                "A non-mistake-only breakdown of every orb-spawn wave: who soaked how many "
                "orbs and what Eternal Venom stack count they were already carrying going in, "
                "plus a per-player participation rate (soaked waves / waves alive) and peak "
                "stack count. Shown on the Mechanics tab."
            ),
        },
        {
            "title": "Eternal Venom death labels",
            "description": (
                "Two different killing-blow ability ids both carry Warcraft Logs' plain "
                '"Eternal Venom" name -- a regular periodic tick death and an instant '
                'stack-cap death -- relabeled as "Eternal Venom (tick)" / "Eternal Venom '
                '(stack cap)" wherever a death is shown. A stack-cap death additionally shows '
                "how many individual fails, orb explosions, and missed Group Soak assignments "
                "that player racked up since their previous death this pull (stacks reset on "
                "death), since that's what actually drove them to the cap."
            ),
        },
        {
            "title": "Broodling interrupts",
            "description": (
                "Mythic only. Each Rouse the Brood spawns 10 Broodlings, one a second, each "
                "casting Visceral Burst until kicked. Every add is listed per set in spawn "
                "order with the spot it spawned at, left/right from the raid's view facing the "
                "bosses: each corner of the room has the same fixed 10 spots, a front left and "
                "front right spot between the bosses, then 2 melee and 2 ranged running out on "
                "each side. Adds are numbered per set within their assignment, the front spots "
                "counting toward their side's melee (Front left melee #1, Left melee #2, ...), "
                "with who kicked each and how far into the cast, and any Bursts it got off "
                "and who they killed. Each set's footer counts who was alive at its start and "
                "who died during it, expandable to names when either isn't clean. An add "
                "kicked before anyone hit it "
                "has no logged position of its own, so its spot is narrowed down from where its "
                "kicker stood and the kick's reach. Shown on the Mechanics tab."
            ),
        },
    ],
    "entombed sentinels": [
        {
            "title": "Mark violations",
            "description": (
                "A player should only ever be gaining stacks of the one Mark their side "
                "currently owes -- Mark of Acid on the Left, Mark of Blood on the Right -- "
                "never the other one, since that means they wandered near the wrong Sentinel. "
                "Which Mark a side owes flips at each intermission's Sentinel swap, read from "
                "each Sentinel's own Vitriolic Stasis self-buff coming off (its length varies "
                "pull to pull, but it's only ever interrupted right as the swap happens), so a "
                "stray old-side Mark right at the swap boundary (the correct-side reapplication "
                "lands the whole raid ~5s after that, confirmed against a real pull) gets 8s of "
                "grace and isn't flagged. Shown on the Mechanics tab as a per-player count of wrong "
                "stacks gained, most to least, each with a collapsible per-occurrence breakdown."
            ),
        },
        {
            "title": "Mark stack extensions",
            "description": (
                "A stricter cut of the wrong stacks above. When the Sentinels swap and the Mark "
                "a side owes flips, a player is meant to let their old Mark expire and pick the "
                "new one up from one stack. Anyone who instead keeps the old Mark reapplying "
                "after the swap, standing near the old Sentinel so its stacks never fall off, "
                "carries the count over from the pre-swap peak, far more damage than a single "
                "stray re-applied stack. A reapplied stack on a still-present Mark extends the "
                "run; a removedebuff or a fresh application (from one stack) ends it and counts "
                "only as an ordinary violation. Listed per player with the highest stack the "
                "carried Mark reached, most to least. Shown on the Mechanics tab."
            ),
        },
        {
            "title": "Mark overstacks",
            "description": (
                "Mark stacks are capped by phase: over 9 before the first intermission, or over "
                "17 in any phase after it, means the player sat in a Sentinel's Mark pulse "
                "(~every 5s) too long. Stack counts are reconstructed per Mark the same way as "
                "the extensions section. Listed per player with their peak stack and the phase "
                "and time it went over, worst first. Shown on the Mechanics tab."
            ),
        },
        {
            "title": "Green circle soaks",
            "description": (
                "Toxic Droplets spawns lots of small circles that anyone helps soak, taking "
                "as many as they can survive. A plain per-player pull-total soak count with no "
                "pass/fail, tagged with each player's side. Side is fixed for the whole pull "
                "from a majority vote over the player's first few Marks, more Mark of Acid "
                "meaning Left and more Mark of Blood meaning Right: the raid holds its ground "
                "while only the Sentinels swap sides at each intermission. Shown on the "
                "Mechanics tab."
            ),
        },
        {
            "title": "Unstable Miasma soaks",
            "description": (
                "Unstable Miasma marks one player, then a few seconds later hits that player's "
                "whole side, splitting the damage across everyone stacked in it. Every "
                "occurrence reconciles the marked side's 10 (Left or Right, fixed from the "
                "first marks): who soaked, who was alive but didn't (flagged), and who was "
                "already dead. Soakers are counted from the damage hit itself, not the Clinging "
                "Murk debuff it leaves behind (that debuff is capped at 8 targets, so a clean "
                "10-soak would otherwise show 2 false misses). Shown on the Mechanics tab."
            ),
        },
        {
            "title": "Helical Toxins numbers",
            "description": (
                "Helical Toxins gives everyone a number that has to be paired with someone "
                "else's to reach a fixed total, or they take damage for every point short. The "
                "number itself is never a real Warcraft Logs stack (confirmed against a live, "
                "fully unfiltered query), so it's read from the resulting hit instead: its "
                "damage lands in clean multiples of a per-pull base amount, and the multiplier "
                "holds constant for as long as the player carries the debuff. Cross-checked "
                "against a raider's own VOD and confirmed exact. Shown per intermission on the "
                "Mechanics tab."
            ),
        },
        {
            "title": "Helical Toxins collisions",
            "description": (
                "Who collided with whom, in order. A collision is read from two players' "
                "debuff events landing on (almost) the same WCL timestamp: a synced "
                "removedebuff with no stack ever gained is a resolved pair, a synced "
                "applydebuffstack is a failed one. A failed pair is tainted for the rest of the "
                "intermission -- they can never resolve themselves, but can go on to taint "
                "someone else's correct pairing too, so the order collisions happened in "
                "matters. Cross-checked against a raider's own VOD and confirmed exact. Shown "
                "per intermission on the Mechanics tab."
            ),
        },
        {
            "title": "Shifting Protovenom pairs",
            "description": (
                "Mythic only. 8 players are marked each set (this mechanic's own marking "
                "cadence, not a real boss intermission), 4 per side (confirmed against a real "
                "pull's own Left/Right split), and have to find a same-side partner and clear "
                "together. Unlike Helical Toxins this debuff never expires or re-stacks on its "
                "own -- it's read purely from synced removedebuff events, since two players "
                "clearing together is the only way it ever drops. A same-tick cluster of more "
                "than 2 players is split by side to recover the real separate pairs (confirmed "
                "against a real pull), but a clean cluster of exactly 2 is trusted as a pair "
                "even across sides, since the last two players left over can legitimately clear "
                "together -- confirmed against a real pull, marking is occasionally uneven (5/3 "
                "instead of 4/4) when a player gets marked with the other side's circle by "
                "mistake, and that cross pair is attributed to whichever side was short a "
                "partner, with the stray player's real side shown alongside them. Shown per set "
                "on the Mechanics tab."
            ),
        },
        {
            "title": "Protovenom Eruptions",
            "description": (
                "A marked Shifting Protovenom player getting too close to an unmarked one "
                "triggers an AoE hit (Protovenom Eruption) on everyone caught in it. Every "
                "eruption is read against real-time marked status to split offenders (still "
                "carrying the debuff) from bystanders (never marked, or already cleared) -- "
                "unrelated to whether the offending player goes on to clear correctly. Shown on "
                "the Mechanics tab."
            ),
        },
    ],
    "the lost explorers": [
        {
            "title": "Mighty Thud soaks",
            "description": (
                "Mighty Thud hits the raid three times in quick succession, and unlike Twin "
                "Fangs' Group Soak every wave expects the whole roster to take the hit rather "
                "than splitting into subgroups. Each of the three waves is reconciled against "
                "the full roster on its own: who got hit, who was alive but missed it, and who "
                "was already dead. Shown per occurrence on the Mechanics tab."
            ),
        },
    ],
    "sszorak": [
        {
            "title": "Mutilate soaks",
            "description": (
                "Mutilate is one of a handful of boss abilities cast in a random order each "
                "pull, and unlike the others it splits the raid into two groups hit one after "
                "the other. Same reconciliation as Twin Fangs' Group Soak, just two waves "
                "instead of three: who was in each wave, who was alive but in neither (a real "
                "assignment miss), and who was already dead. Unlike Group Soak, the two waves "
                "are never a fixed raid-wide split -- who lands in wave 1 vs wave 2 reshuffles "
                "every occurrence. Shown per occurrence on the Mechanics tab."
            ),
        },
    ],
}


def custom_boss_logic(boss_name: str) -> list[dict[str, str]]:
    """CUSTOM_BOSS_LOGIC entries for boss_name, matched case-insensitively (same convention as
    Fight.boss_name/Boss.name matching elsewhere). Empty for any boss with no hardcoded,
    non-BossFlaggedAbility-configurable mechanics.
    """
    return CUSTOM_BOSS_LOGIC.get(boss_name.lower(), [])


def distinct_ability_names(
    events: list[dict[str, Any]],
    exclude_self_sourced: bool = False,
    allowed_source_ids: set[int] | None = None,
    exclude_source_ids: set[int] | None = None,
) -> list[dict[str, Any]]:
    """Distinct {name, ability_id, icon} seen in an event list, stored on
    FightRawEvents.damage_ability_names/debuff_ability_names at ingest time.

    A single pull's damage_taken/debuffs can be tens of thousands of events: searching/
    browsing BossFlaggedAbility candidates by unnesting that directly for every officer
    keystroke is prohibitively slow (confirmed: 13s+ for a boss with 234 ingested pulls). This
    is the small (dozens of entries) cached index search uses instead.

    `exclude_self_sourced=True` (used for damage_taken, which -- unlike debuffs -- isn't already
    restricted to NPC-sourced entries upstream) drops events where `sourceID == targetID`: a
    player damaging themselves (e.g. Burning Rush) rather than a boss mechanic, so it shouldn't
    show up as an avoidable-damage/heal-absorb/display-name candidate. Same "source == target
    means self-inflicted" convention already used for FightRawEvents.dawn_crystal_debuffs.
    Also drops SELF_INFLICTED_ABILITY_IDS regardless of source, for spells WCL doesn't attribute
    to their own caster this way (see that constant's own comment).

    `allowed_source_ids`/`exclude_source_ids` filter by sourceID beyond the self-sourced case
    above -- needed for mechanics like Coiled Altar's Mind Control, which briefly makes a player
    hostile to the raid: their normal spec abilities then show up as ordinary damage_taken
    events (sourced from another player, not from themselves), so exclude_self_sourced alone
    doesn't catch them. Callers with the full report actor list pass `allowed_source_ids` (an
    NPC-only allow-list, e.g. bot/cogs/logs.py's npc_source_ids); callers working only from an
    already-stored FightRawEvents row (no live actor types available) pass `exclude_source_ids`
    (a roster-player deny-list built from the stored player_details via `player_actor_ids`).
    """
    seen: dict[str, dict[str, Any]] = {}
    for event in events:
        if exclude_self_sourced and (
            event.get("sourceID") == event.get("targetID")
            or event.get("abilityGameID") in SELF_INFLICTED_ABILITY_IDS
        ):
            continue
        source_id = event.get("sourceID")
        if allowed_source_ids is not None and source_id not in allowed_source_ids:
            continue
        if exclude_source_ids is not None and source_id in exclude_source_ids:
            continue
        name = _ability_name(event)
        if name not in seen:
            seen[name] = {
                "name": name,
                "ability_id": event.get("abilityGameID"),
                "icon": event.get("ability_icon"),
            }
    return sorted(seen.values(), key=lambda a: a["name"])


def player_actor_ids(
    player_details: dict[str, list[dict[str, Any]]] | list,
) -> set[int]:
    """Actor ids for every roster player in a fight's player_details.

    Used to build `distinct_ability_names`'s `exclude_source_ids` from an already-stored
    FightRawEvents row, where the live WCL actor list (and its `type` field) isn't available --
    see that function's docstring. WCL returns an empty list (not the usual {tanks, healers,
    dps} dict) for zero-duration filler fights with no roster, same edge case
    player_talents_from_details handles.
    """
    if isinstance(player_details, list):
        return set()
    return {
        player["id"]
        for role_players in player_details.values()
        for player in role_players
    }


def distinct_death_only_ability_names(
    deaths: list[dict[str, Any]], damage_taken: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Distinct {name, ability_id, icon} of killing abilities (Deaths' killing_ability_name/
    killingAbilityGameID/killing_ability_icon) that never appear anywhere in this fight's own
    damage_taken -- an outright kill with no corresponding DamageTaken event (e.g. an
    instant-kill mechanic), so it would never surface via damage_ability_names' avoidable-
    damage/display-name search. Stored on FightRawEvents.death_only_ability_names, unioned into
    that search alongside damage_ability_names (see
    web/routers/settings.py:_search_boss_ability_names).

    Checked against every damage_taken name, not just distinct_ability_names'
    exclude_self_sourced=True cache: a self-inflicted killing blow (e.g. Shadow Word: Death)
    still generated a real DamageTaken event, so it's correctly excluded here even though it's
    also filtered out of the avoidable-damage candidate list for being self-sourced.
    """
    damage_names = {_ability_name(e) for e in damage_taken}
    seen: dict[str, dict[str, Any]] = {}
    for death in deaths:
        ability_id = death.get("killingAbilityGameID")
        if ability_id is None:
            continue
        name = death.get("killing_ability_name") or "Unknown Ability"
        if name in damage_names or name in seen:
            continue
        seen[name] = {
            "name": name,
            "ability_id": ability_id,
            "icon": death.get("killing_ability_icon"),
        }
    return sorted(seen.values(), key=lambda a: a["name"])
