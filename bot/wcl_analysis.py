"""Turns raw Warcraft Logs events into the per-fight analysis dict stored on Fight.analysis.

Events only carry `abilityGameID`/`killingAbilityGameID`, not a resolved name, so the caller
(bot/cogs/logs.py) must annotate each event with `ability_name` (and deaths with
`killing_ability_name`) using the report's `masterData.abilities` id->name map before calling
`analyze_fight`. Verified against a real ingested report on 2026-07-01.
"""

import re
from bisect import bisect_left
from collections import defaultdict
from typing import Any

DEATH_WINDOW_MS = 10_000
# How close together Midnight Falls' 3 concurrent Termination Matrix applybuff timestamps have
# to be to count as the same wave -- confirmed against the live API they don't always share one
# exact millisecond (e.g. 899461 + 899462 for one real wave's 3 adds).
WAVE_START_CLUSTER_MS = 50
# How close a resource sample (from damage/healing events) has to be to a consumable cast to
# be trusted as "the HP they used it at" -- consumable casts don't carry their own resource
# snapshot, so this is always an approximation from the nearest sampled event.
HP_SAMPLE_MAX_GAP_MS = 5_000
# A landed Terminate cast's WCL "cast" (fire) event -- and the immediate recast that follows it
# -- both land at essentially the same timestamp as the cast starting, but the death it causes is
# logged slightly later (damage travel/processing delay) -- confirmed against real pulls up to
# ~300ms. Without this grace, a death landing just after the window's nominal close (the recast's
# own begincast) would fail to match the landed attempt that actually caused it.
TERMINATE_LANDED_DEATH_GRACE_MS = 500
# 4 successful kicks always defeats a Termination Matrix add. WCL doesn't reliably log the
# resulting full-stack "removebuff" event for this, though (confirmed against a real pull with 4
# clean "removebuffstack" kicks and no removebuff at all, likely tied to the same marker-reuse
# behavior noted below -- a kicker's macro retargeting mid-fight can interfere with the log line)
# -- so a track is counted as dead once it reaches this many kicks, independent of whether the
# raw event itself was typed removebuffstack or removebuff.
TERMINATE_TOTAL_STACKS = 4
# The raid's own marking convention for Termination Matrix adds -- confirmed against every
# Terminate event across every ingested pull in the database (2026-07), the raid-target marker
# is always one of these three (Circle/Diamond/Triangle) and no other. When a wave's 3 adds
# include exactly one that never gets marked at all, and the other two account for exactly two
# of these three markers, the unmarked one has to be the third by elimination -- the raid simply
# never called it out, not that it could plausibly be any other marker.
TERMINATE_MARKER_POOL = frozenset({2, 3, 4})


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
    filler fights with no roster -- treat that as an empty actor list.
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
    that doesn't carry its own resource sample -- WCL only samples roughly once/sec/actor.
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
    (target_id, ability_name) -- used for BossFlaggedAbility kind="heal_absorb" matching, since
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
    each a {ability_id, name, icon} dict) active on `target_id` at `ts` -- shown next to a
    healthstone/healing-potion use so officers can see it was popped while, say, a heal-absorb
    shield was still up. Matched by ability_id (icon already resolved and stored on the row at
    flag time), not name -- see BossFlaggedAbility's docstring for why.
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
    aren't class- or talent-gated -- everyone can carry one.

    Healthstone/healing potions share Blizzard's "Potion" category cooldown, which in practice
    means at most one use per pull rather than a real elapsed-time cooldown -- so they're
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
        # this specific pull -- a consumable nobody used this pull would otherwise show blank.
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
            # No cooldown value set yet (e.g. bulk-added and not filled in via Edit) -- we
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


def _resolve_terminate_cast_attempts(
    wave_casts: list[dict[str, Any]],
    wave_buffs: list[dict[str, Any]],
    total_adds: int,
) -> list[dict[str, Any]]:
    """Resolve every Terminate cast attempt in one wave to a specific add "track" and an
    outcome -- "kicked" (a stack-decrement landed before the add's next cast began), "landed"
    (the add began its next cast with no stack-decrement in between, so the previous one
    connected uninterrupted), or "pending" (the wave's data ran out before this cast resolved
    either way -- still a valid landed-death candidate, since nothing else in the data explains
    a death during its window).

    No per-instance actor id exists on these events (WCL collapses every concurrent Termination
    Matrix add onto one shared actor id), so a track is just "whichever pending cast this event
    most plausibly belongs to": resolved by raid-target marker whenever one's known, otherwise
    by FIFO order among the tracks currently missing one. A track's marker is applied to *all*
    of its attempts (even ones recorded before the marker was known) rather than only attempts
    from the point it was learned onward -- confirmed against the live API that a freshly marked
    add's opening cast is often marker-less on every event (Buffs/Casts/Interrupts alike) while
    its very next cast reliably carries the marker, so waiting to backfill would otherwise leave
    that opening cast permanently unidentified even once its identity becomes knowable.

    WCL's `"cast"` event (the cast actually firing, as opposed to `"begincast"` starting it) is
    used as an explicit, precisely-timed "this pending attempt just landed" signal whenever it's
    present. Without it, "landed" can only be inferred retroactively once the *next* begincast
    shows up, which leaves a track wrongly marked "still mid-cast" for the whole gap in between --
    confirmed against a real pull where an add that's marker-less for the entire fight (the raid
    never called it) sat "busy" through that gap, so the next marker-less begincast got handed to
    a *different*, already-idle-but-marked track instead of correctly continuing this one.
    """
    begincasts = sorted(
        (e for e in wave_casts if e["type"] == "begincast"),
        key=lambda e: e["timestamp"],
    )
    cast_fires = sorted(
        (e for e in wave_casts if e["type"] == "cast"), key=lambda e: e["timestamp"]
    )
    kicks = sorted(
        (e for e in wave_buffs if e["type"] in ("removebuffstack", "removebuff")),
        key=lambda e: e["timestamp"],
    )
    if not begincasts:
        return []

    tracks: list[dict[str, Any]] = []

    def pick_for_begincast(marker: int | None) -> dict[str, Any]:
        if marker is not None:
            for t in tracks:
                if t["marker"] == marker and not t["dead"]:
                    return t
        idle = [t for t in tracks if t["pending_start_ts"] is None and not t["dead"]]
        idle_unmarked = [t for t in idle if t["marker"] is None]
        pool = idle_unmarked or idle
        if pool:
            return min(pool, key=lambda t: t["idle_since"] or 0)
        if len(tracks) < total_adds:
            track = {
                "marker": marker,
                "pending_start_ts": None,
                "idle_since": None,
                "dead": False,
                "attempts": [],
            }
            tracks.append(track)
            return track
        # More distinct casts observed than total_adds -- a data anomaly. Fall back to whichever
        # live track has been idle longest rather than crashing or silently dropping the cast.
        alive = [t for t in tracks if not t["dead"]] or tracks
        return min(alive, key=lambda t: t["idle_since"] or 0)

    def pick_pending(marker: int | None) -> dict[str, Any] | None:
        """Used by both kicks and cast-fire events: both resolve *some* currently mid-cast
        track, preferring a marker match, then FIFO among the marker-less pending ones."""
        pending = [
            t for t in tracks if t["pending_start_ts"] is not None and not t["dead"]
        ]
        if marker is not None:
            for t in pending:
                if t["marker"] == marker:
                    return t
        pending_unmarked = [t for t in pending if t["marker"] is None]
        pool = pending_unmarked or pending
        return min(pool, key=lambda t: t["pending_start_ts"]) if pool else None

    def learn_marker(target: dict[str, Any], marker: int | None) -> None:
        """A raid-target marker is meant to stay fixed on one add for the whole wave -- a macro
        moving it mid-wave (confirmed to happen in practice) is an operator action, not the log
        contradicting itself, so once a track has a marker it's never replaced (this only ever
        sets it the first time, from None). The one exception is backfilling the add's opening
        cast specifically, whose marker is frequently missing from every event due to
        SET_RAID_TARGET registration lag, confirmed reliably resolved by its very next cast.
        That's a data-arrival-order fix, not a real mid-wave reassignment, so it's deliberately
        scoped to *only* a track's first-ever attempt (`len(attempts) == 1`) rather than
        whatever's currently last in the list -- confirmed against a real pull where a marker
        genuinely re-assigned mid-wave (onto a track already several attempts in) would otherwise
        have wrongly back-dated onto an unrelated, much earlier attempt just because it happened
        to be last-appended at that point in the replay.
        """
        if marker is None or target["marker"] is not None:
            return
        target["marker"] = marker
        if len(target["attempts"]) == 1 and target["attempts"][-1]["marker"] is None:
            target["attempts"][-1]["marker"] = marker

    events = sorted(
        [
            (e["timestamp"], "kick", e.get("targetMarker"), e["type"] == "removebuff")
            for e in kicks
        ]
        + [(e["timestamp"], "cast", e.get("sourceMarker"), False) for e in cast_fires]
        + [
            (e["timestamp"], "begincast", e.get("sourceMarker"), False)
            for e in begincasts
        ],
        # Same-timestamp ties: a kick must resolve before a cast/begincast at that instant can be
        # considered, and a cast-fire (closing out the attempt it belongs to) before the
        # begincast that immediately follows it opens a new one.
        key=lambda x: (x[0], {"kick": 0, "cast": 1, "begincast": 2}[x[1]]),
    )

    for ts, kind, marker, full_clear in events:
        if kind == "begincast":
            target = pick_for_begincast(marker)
            learn_marker(target, marker)
            if target["pending_start_ts"] is not None:
                # No "cast" fire event closed this out first -- fall back to inferring landed
                # from the next begincast's mere existence (see docstring).
                target["attempts"].append(
                    {
                        "start_ts": target["pending_start_ts"],
                        "outcome": "landed",
                        "resolved_ts": ts,
                        "marker": target["marker"],
                    }
                )
            target["pending_start_ts"] = ts
            target["idle_since"] = None
        elif kind == "cast":
            target = pick_pending(marker)
            if target is None:
                continue
            learn_marker(target, marker)
            target["attempts"].append(
                {
                    "start_ts": target["pending_start_ts"],
                    "outcome": "landed",
                    "resolved_ts": ts,
                    "marker": target["marker"],
                }
            )
            target["pending_start_ts"] = None
            target["idle_since"] = ts
        else:
            target = pick_pending(marker)
            if target is None:
                continue
            learn_marker(target, marker)
            target["attempts"].append(
                {
                    "start_ts": target["pending_start_ts"],
                    "outcome": "kicked",
                    "resolved_ts": ts,
                    "marker": target["marker"],
                }
            )
            # 4 successful kicks (this one included) defeats the add for good -- see
            # TERMINATE_TOTAL_STACKS. Without this, a track that reached 0 stacks stayed "idle"
            # and eligible, so a later marker-less begincast that actually belonged to a
            # different, still-active add got wrongly reassigned to the dead one instead.
            kicked_count = sum(
                1 for a in target["attempts"] if a["outcome"] == "kicked"
            )
            if full_clear or kicked_count >= TERMINATE_TOTAL_STACKS:
                target["dead"] = True
            target["pending_start_ts"] = None
            target["idle_since"] = ts

    for t in tracks:
        if t["pending_start_ts"] is not None:
            t["attempts"].append(
                {
                    "start_ts": t["pending_start_ts"],
                    "outcome": "pending",
                    "resolved_ts": None,
                    "marker": t["marker"],
                }
            )

    # A wave's 3 adds are always drawn from TERMINATE_MARKER_POOL -- if only two distinct markers
    # were ever directly observed across the *whole* wave, any attempt still without one has to
    # be the third by elimination. Deliberately checked per-attempt (not "does this track have no
    # marker at all") so a track that starts unmarked and only gets marked later mid-wave (a
    # marker moved onto it, see learn_marker) still gets its earlier, genuinely-never-marked
    # attempts named correctly, without that later real marker being treated as covering them.
    all_attempts = [a for t in tracks for a in t["attempts"]]
    if total_adds == len(tracks) == 3:
        observed = {a["marker"] for a in all_attempts if a["marker"] is not None}
        missing = TERMINATE_MARKER_POOL - observed
        if (
            observed <= TERMINATE_MARKER_POOL
            and len(observed) == 2
            and len(missing) == 1
        ):
            inferred = next(iter(missing))
            for a in all_attempts:
                if a["marker"] is None:
                    a["marker"] = inferred
                    a["marker_inferred"] = True

    # track_id lets a caller group attempts by physical add even when the marker never resolved.
    return [
        {"track_id": i, "marker_inferred": False, **attempt}
        for i, t in enumerate(tracks)
        for attempt in t["attempts"]
    ]


def _slice_terminate_wave(
    termination_matrix_buffs: list[dict[str, Any]],
    termination_matrix_casts: list[dict[str, Any]],
    termination_matrix_interrupts: list[dict[str, Any]],
    death_ts: int,
) -> (
    tuple[int, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], int]
    | None
):
    """Find which Termination Matrix wave `death_ts` falls in and slice each event list down to
    just that wave. Returns `(wave_index, wave_buffs, wave_casts, wave_interrupts, total_adds)`,
    or None if there's no wave covering this death.
    """
    if not termination_matrix_buffs:
        return None

    buffs = sorted(termination_matrix_buffs, key=lambda e: e["timestamp"])
    # The 3 concurrent adds' applybuff events don't always share one exact millisecond
    # (confirmed against the live API: a real wave logged as 899461 + 899462 for its 3 adds) --
    # cluster timestamps within WAVE_START_CLUSTER_MS of each other into one wave, keyed by the
    # earliest, rather than deduping by exact match and silently splitting one wave into two.
    raw_wave_ts = sorted({e["timestamp"] for e in buffs if e["type"] == "applybuff"})
    wave_starts: list[int] = []
    for ts in raw_wave_ts:
        if wave_starts and ts - wave_starts[-1] <= WAVE_START_CLUSTER_MS:
            continue
        wave_starts.append(ts)
    if not wave_starts:
        return None

    wave_index = None
    wave_start_ts = None
    for i, ws in enumerate(wave_starts):
        if ws <= death_ts:
            wave_index = i
            wave_start_ts = ws
        else:
            break
    if wave_index is None:
        return None
    wave_end_ts = (
        wave_starts[wave_index + 1] if wave_index + 1 < len(wave_starts) else None
    )

    def in_wave(ts: int) -> bool:
        return ts >= wave_start_ts and (wave_end_ts is None or ts < wave_end_ts)

    wave_buffs = [e for e in buffs if in_wave(e["timestamp"])]
    wave_casts = [e for e in termination_matrix_casts if in_wave(e["timestamp"])]
    wave_interrupts = [
        e for e in termination_matrix_interrupts if in_wave(e["timestamp"])
    ]

    total_adds = sum(
        1
        for e in wave_buffs
        if e["timestamp"] - wave_start_ts <= WAVE_START_CLUSTER_MS
        and e["type"] == "applybuff"
    )
    if total_adds == 0:
        return None

    return wave_index, wave_buffs, wave_casts, wave_interrupts, total_adds


def terminate_add_context(
    termination_matrix_buffs: list[dict[str, Any]],
    termination_matrix_casts: list[dict[str, Any]],
    termination_matrix_interrupts: list[dict[str, Any]],
    death_ts: int,
) -> dict[str, Any] | None:
    """Identify which "wave" of Midnight Falls' Termination Matrix adds killed this death, and
    (when derivable) which raid-target-marked add it was.

    Each wave starts with 3 adds simultaneously gaining a 4-stack "Terminate" buff (logged as 3
    duplicate applybuff/applybuffstack event groups sharing one timestamp, since WCL gives all 3
    concurrent adds the same shared actor id -- no per-instance id to key off, confirmed against
    the live API on Casts events too). Each successful interrupt removes one stack; an add that
    reaches 0 stacks (a "removebuff" event) was fully handled.

    Resolution is primarily per-cast, not per-wave: `_resolve_terminate_cast_attempts` replays
    every begincast/kick in the wave and figures out, per add "track", which of its individual
    cast attempts connected uninterrupted ("landed") vs. got kicked. A death's candidates are
    whichever landed (or still-open/"pending") attempts had `death_ts` fall inside their window
    -- this resolves early-wave deaths (e.g. a missed kick on an add's 2nd cast) directly, unlike
    waiting for a full 4-stack clear, which usually hasn't happened yet that early and previously
    left most early deaths at 3-way "could be any of them" ambiguity (confirmed against real
    ingested waves).

    Falls back to the older whole-wave elimination (every marker used this wave, minus markers
    confirmed cleared by death_ts) when there's no Casts data to replay at all -- e.g. an
    archived report ingested before Casts/Interrupts were captured, and never backfilled.

    A definitively-3-or-more-way ambiguity is left fully unresolved (`marker: None`) rather than
    reported as "could be any of them", which is true but useless. A 2-way ambiguity gets a soft
    lean, not a coin flip: whichever candidate's window starts closer to death_ts is more likely
    the one whose cast just landed -- `marker`/`kicks_landed` is always the likely candidate,
    `marker_alt`/`kicks_landed_alt` the other.

    kicks_landed is counted directly from Buffs decrement events (removebuffstack/removebuff)
    scoped to the resolved marker, cross-checked against Interrupts events for the same marker --
    the two should always agree (each interrupt removes exactly one stack), so a mismatch means
    a marker gap affected this specific count and it's flagged (`kicks_landed_uncertain`) rather
    than silently trusted.
    """
    sliced = _slice_terminate_wave(
        termination_matrix_buffs,
        termination_matrix_casts,
        termination_matrix_interrupts,
        death_ts,
    )
    if sliced is None:
        return None
    wave_index, wave_buffs, wave_casts, wave_interrupts, total_adds = sliced

    buffs_before_death = [e for e in wave_buffs if e["timestamp"] <= death_ts]

    def kicks_landed_for(marker: int) -> tuple[int, bool]:
        buff_count = sum(
            1
            for e in buffs_before_death
            if e["type"] in ("removebuffstack", "removebuff")
            and e.get("targetMarker") == marker
        )
        interrupt_count = sum(
            1
            for e in wave_interrupts
            if e["timestamp"] <= death_ts and e.get("targetMarker") == marker
        )
        return buff_count, buff_count != interrupt_count

    def last_seen_before_death(marker: int) -> int | None:
        timestamps = [
            e["timestamp"]
            for e in (*wave_buffs, *wave_interrupts)
            if e["timestamp"] <= death_ts and e.get("targetMarker") == marker
        ] + [
            e["timestamp"]
            for e in wave_casts
            if e["timestamp"] <= death_ts and e.get("sourceMarker") == marker
        ]
        return max(timestamps) if timestamps else None

    def legacy_candidate_markers() -> list[int] | None:
        """Whole-wave elimination fallback for waves with no Casts data to replay."""
        cleared_events = [e for e in buffs_before_death if e["type"] == "removebuff"]
        if total_adds - len(cleared_events) <= 0:
            return None
        cleared_markers = {
            e["targetMarker"]
            for e in cleared_events
            if e.get("targetMarker") is not None
        }

        def markers_in(events: list[dict[str, Any]], field: str) -> set[int]:
            return {e[field] for e in events if e.get(field) is not None}

        all_markers = (
            markers_in(wave_buffs, "targetMarker")
            | markers_in(wave_casts, "sourceMarker")
            | markers_in(wave_interrupts, "targetMarker")
        )
        return sorted(all_markers - cleared_markers) or None

    resolved_via_attempts = False
    if termination_matrix_casts:
        attempts = _resolve_terminate_cast_attempts(wave_casts, wave_buffs, total_adds)
        # A "landed" attempt's cast is still in flight for the ~2s between start_ts and
        # resolved_ts (the moment it actually fires, confirmed against the live API: the
        # recast's own begincast lands at the same timestamp as the "cast" fire event) -- nothing
        # can have died to it before then, so the window starts at resolved_ts, not start_ts
        # (confirmed against a real pull: using start_ts let an add's *next* landed cast, whose
        # real impact was 1.8s later, wrongly appear as a third candidate for an earlier death).
        # "pending" has no resolved_ts at all (the wave's data just ran out), so start_ts is the
        # best available lower bound there.
        window_candidates = [
            a
            for a in attempts
            if (
                a["outcome"] == "landed"
                and a["resolved_ts"]
                <= death_ts
                <= a["resolved_ts"] + TERMINATE_LANDED_DEATH_GRACE_MS
            )
            or (a["outcome"] == "pending" and a["start_ts"] <= death_ts)
        ]
        candidate_markers = sorted(
            {a["marker"] for a in window_candidates if a["marker"] is not None}
        )
        # A landed/pending window covering the death with no marker ever resolved for it can't
        # be named -- but it's still a real candidate, so it forces ambiguity below rather than
        # being silently dropped.
        if any(a["marker"] is None for a in window_candidates):
            candidate_markers.append(-1)
        if not candidate_markers:
            candidate_markers = legacy_candidate_markers() or []
        else:
            resolved_via_attempts = True
        inferred_markers = {a["marker"] for a in attempts if a["marker_inferred"]}
        # Which specific track is behind each candidate marker for *this* death -- needed so
        # kicks_landed_for_resolved doesn't blend a different track's kick history into this
        # one's count just because they happen to share a marker (see below).
        marker_to_track_id = {
            a["marker"]: a["track_id"]
            for a in window_candidates
            if a["marker"] is not None
        }
    else:
        candidate_markers = legacy_candidate_markers() or []
        inferred_markers = set()
        marker_to_track_id = {}

    def kicks_landed_for_resolved(marker: int) -> tuple[int, bool]:
        """Counts kicks from the resolved attempts list (marker backfilled per track) rather
        than by literal raw targetMarker match -- a track's early kicks are frequently still
        marker-less in the raw event (see _resolve_terminate_cast_attempts), so counting by
        literal match undercounts by however many of those early kicks belong to this marker
        (confirmed against a real pull: the raid saw 2 stacks left on the culprit at death, i.e.
        2 kicks landed, but literal-match counting only found 1 -- its opening kick was
        unmarked in the raw Buffs/Interrupts data and only revealed on its next cast).

        Scoped to the specific track behind this death's candidate, not just the marker value --
        a raid-target mark moved onto a different, already-active track mid-wave (see
        _resolve_terminate_cast_attempts) would otherwise inherit whatever kick count the
        previous, unrelated holder of that mark had racked up before it died.
        """
        track_id = marker_to_track_id.get(marker)
        kicked_ts = [
            a["resolved_ts"]
            for a in attempts
            if a["marker"] == marker
            and a["track_id"] == track_id
            and a["outcome"] == "kicked"
            and a["resolved_ts"] <= death_ts
        ]
        interrupt_ts = [
            e["timestamp"] for e in wave_interrupts if e["timestamp"] <= death_ts
        ]
        matched = sum(
            1 for ts in kicked_ts if any(abs(ts - its) <= 5 for its in interrupt_ts)
        )
        return len(kicked_ts), matched != len(kicked_ts)

    if not candidate_markers:
        return None

    if len(candidate_markers) > 2 or -1 in candidate_markers:
        return {
            "wave": wave_index + 1,
            "marker": None,
            "marker_alt": None,
            "kicks_landed": None,
            "kicks_landed_alt": None,
            "kicks_landed_uncertain": False,
            "marker_inferred": False,
            "marker_alt_inferred": False,
            "marker_tied": False,
            "total_stacks": 4,
        }

    count_kicks = (
        kicks_landed_for_resolved if resolved_via_attempts else kicks_landed_for
    )

    if len(candidate_markers) == 1:
        marker = candidate_markers[0]
        kicks_landed, uncertain = count_kicks(marker)
        return {
            "wave": wave_index + 1,
            "marker": marker,
            "marker_alt": None,
            "kicks_landed": kicks_landed,
            "kicks_landed_alt": None,
            "kicks_landed_uncertain": uncertain,
            "marker_inferred": marker in inferred_markers,
            "marker_alt_inferred": False,
            "marker_tied": False,
            "total_stacks": 4,
        }

    a, b = candidate_markers
    if resolved_via_attempts:
        # Both candidates come from real landed-cast windows that each independently cover
        # death_ts -- confirmed against a real pull that "closer timestamp to death" is not a
        # reliable tiebreak here (the further-away candidate was the actual culprit), unlike the
        # legacy whole-wave elimination path below, where "last seen" is the only signal at all.
        # Ascending order only, no lean -- marker_tied tells a caller not to render one as more
        # likely than the other.
        likely, other = min(a, b), max(a, b)
        tied = True
    else:
        last_a, last_b = last_seen_before_death(a), last_seen_before_death(b)
        if last_b is None or (last_a is not None and last_a >= last_b):
            likely, other = a, b
        else:
            likely, other = b, a
        tied = False
    kicks_landed, uncertain = count_kicks(likely)
    kicks_landed_alt, uncertain_alt = count_kicks(other)
    return {
        "wave": wave_index + 1,
        "marker": likely,
        "marker_alt": other,
        "kicks_landed": kicks_landed,
        "kicks_landed_alt": kicks_landed_alt,
        "kicks_landed_uncertain": uncertain or uncertain_alt,
        "marker_inferred": likely in inferred_markers,
        "marker_alt_inferred": other in inferred_markers,
        "marker_tied": tied,
        "total_stacks": 4,
    }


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
    termination_matrix_buffs: list[dict[str, Any]] | None = None,
    termination_matrix_casts: list[dict[str, Any]] | None = None,
    termination_matrix_interrupts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """talent_gated_names/player_talents are optional so this stays usable without a synced
    talent_nodes table; when omitted, no cooldown is treated as talent-gated (today's behavior).
    healing is optional/empty for fights ingested before it started being fetched.
    tracked_abilities is every officer-configured TrackedAbility row (bot/tracked_abilities.py)
    -- class defensive/external/raid cooldowns (wow_class set) plus universal healthstone/
    healing/combat potions (wow_class None), each already carrying whatever ability_id/icon
    has self-healed onto it from being cast in any previously-ingested pull.

    Boss-applied Debuffs aren't taken here -- BossFlaggedAbility (kind="heal_absorb") config can
    change after ingest, so which debuffs matter is resolved live per request in
    web/routers/logs.py, not baked into this stored analysis (same reasoning as avoidable
    damage -- see bot/wcl_analysis.py:avoidable_damage_hits).
    """
    talent_gated_names = talent_gated_names or set()
    player_talents = player_talents or {}
    healing = healing or []
    tracked_abilities = tracked_abilities or []
    termination_matrix_buffs = termination_matrix_buffs or []
    termination_matrix_casts = termination_matrix_casts or []
    termination_matrix_interrupts = termination_matrix_interrupts or []
    consumables = [a for a in tracked_abilities if a["wow_class"] is None]
    class_cooldowns_by_class: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for a in tracked_abilities:
        if a["wow_class"]:
            class_cooldowns_by_class[a["wow_class"]].append(a)
    defensive_buff_names = {
        a["name"] for a in tracked_abilities if a["kind"] in ("defensive", "external")
    }
    # WCL synthesizes a "fake" Casts event for every tick of a channeled ability (e.g.
    # Tranquility, Divine Hymn), alongside the one genuine cast -- drop those so channels show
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
        if entry["killing_ability"] == "Terminate":
            entry["terminate_context"] = terminate_add_context(
                termination_matrix_buffs,
                termination_matrix_casts,
                termination_matrix_interrupts,
                death_ts,
            )

        window_start = death_ts - DEATH_WINDOW_MS
        hits = _events_for_target_in_window(
            damage_taken, target_id, window_start, death_ts
        )
        # WCL's Healing dataType returns both real "heal" events and "absorbed" events (a
        # damage shield being consumed, e.g. Will of the Necropolis) -- kept separate since a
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
    data already in FightRawEvents.casts plus the current TrackedAbility config -- no need to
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
    alongside real ability uses with no separate UI path. icon/ability_id are left unset -- the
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
    see shared/models.py -- as the lean, page-ready source for the per-boss consistency view,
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
        # where who it was cast *on* matters as much as who cast it -- every other kind is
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
    actor_lookup: dict[int, dict[str, Any]],
    avoidable_ids: set[int],
) -> list[dict[str, Any]]:
    """Every hit on an officer-flagged avoidable ability, whole fight, any target. Matched by
    ability_id, not name -- see BossFlaggedAbility's docstring for why.
    """
    if not avoidable_ids:
        return []
    hits = []
    for event in damage_taken:
        if event.get("abilityGameID") not in avoidable_ids:
            continue
        name = _ability_name(event)
        target = actor_lookup.get(event["targetID"])
        if target is None:
            continue
        hit_points = event.get("hitPoints")
        max_hit_points = event.get("maxHitPoints")
        hp_pct_after = (
            round(100 * hit_points / max_hit_points)
            if hit_points is not None and max_hit_points
            else None
        )
        hits.append(
            {
                "player": target["name"],
                "class": target.get("class"),
                "ability": name,
                "ability_id": event.get("abilityGameID"),
                "icon": event.get("ability_icon"),
                "timestamp_ms": event["timestamp"],
                "amount": event.get("amount", 0),
                "hp_pct_after": hp_pct_after,
            }
        )
    hits.sort(key=lambda e: e["timestamp_ms"])
    return hits


# Midnight Falls-specific: getting hit by any of these while holding a Dawn Crystal (marked by
# the self-applied "Glimmering" debuff) spawns a soak orb on the floor -- a mistake regardless of
# BossFlaggedAbility config, so this is hardcoded rather than officer-configurable.
DAWN_CRYSTAL_DANGEROUS_ABILITIES = {
    "Heaven's Glaives",
    "Dark Quasar",
    "Starsplinter",
    "Criticality",
}
# Heaven's Glaives (and possibly the others) sweeps across a target several times as it moves,
# logging one damage event per tick a few hundred ms apart -- confirmed against real pulls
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
    crystal" -- damage amount/hp% aren't relevant to that framing, so unlike
    avoidable_damage_hits() this doesn't carry them.

    Consecutive same-player/same-ability hits within DAWN_CRYSTAL_CLUSTER_WINDOW_MS are merged
    into one entry (first hit's timestamp) -- otherwise a single multi-tick Glaives sweep would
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


def distinct_ability_names(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Distinct {name, ability_id, icon} seen in an event list, stored on
    FightRawEvents.damage_ability_names/debuff_ability_names at ingest time.

    A single pull's damage_taken/debuffs can be tens of thousands of events -- searching/
    browsing BossFlaggedAbility candidates by unnesting that directly for every officer
    keystroke is prohibitively slow (confirmed: 13s+ for a boss with 234 ingested pulls). This
    is the small (dozens of entries) cached index search uses instead.
    """
    seen: dict[str, dict[str, Any]] = {}
    for event in events:
        name = _ability_name(event)
        if name not in seen:
            seen[name] = {
                "name": name,
                "ability_id": event.get("abilityGameID"),
                "icon": event.get("ability_icon"),
            }
    return sorted(seen.values(), key=lambda a: a["name"])
