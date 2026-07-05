"""Resolves a BossPositionWindow's configured phase indices into actual pull timestamps, and
turns raw WCL DamageTaken/Healing events into normalized player position samples for the
position-playback view in /logs/ (see web/routers/logs.py).
"""

from typing import Any


def resolve_window_ms(
    phase_transitions: list[dict[str, Any]],
    start_phase_id: int,
    start_offset_ms: int,
    end_phase_id: int,
    end_offset_ms: int,
) -> tuple[int, int] | None:
    """Returns (start_ms, end_ms) relative to the fight's own timeline, or None if this pull
    never reached the configured phase (wipe before that point, or an encounter with no phases).
    """
    transitions_by_id = {t["id"]: t["startTime"] for t in phase_transitions}
    start_time = transitions_by_id.get(start_phase_id)
    end_time = transitions_by_id.get(end_phase_id)
    if start_time is None or end_time is None:
        return None
    return start_time + start_offset_ms, end_time + end_offset_ms


_BOUNDING_BOX_PADDING = 0.08


def derive_bounding_box(xs: list[float], ys: list[float]) -> dict[str, float]:
    """Computes a padded, forced-square bounding box from a set of raw x/y coordinates.

    Forced square (the shorter axis is padded out to match the longer one, centered) since the
    playback view's SVG container is always square (`aspect-square`) -- a non-square box would
    make the dot grid's aspect ratio mismatch the container, silently distorting an
    officer-uploaded map image behind it.
    """
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    x_pad = (max_x - min_x) * _BOUNDING_BOX_PADDING
    y_pad = (max_y - min_y) * _BOUNDING_BOX_PADDING
    min_x, max_x = min_x - x_pad, max_x + x_pad
    min_y, max_y = min_y - y_pad, max_y + y_pad

    span = max(max_x - min_x, max_y - min_y)
    if span:
        center_x = (min_x + max_x) / 2
        center_y = (min_y + max_y) / 2
        min_x, max_x = center_x - span / 2, center_x + span / 2
        min_y, max_y = center_y - span / 2, center_y + span / 2
    return {"minX": min_x, "minY": min_y, "maxX": max_x, "maxY": max_y}


def merge_position_samples(
    damage_events: list[dict[str, Any]],
    healing_events: list[dict[str, Any]],
    actor_lookup: dict[int, dict[str, Any]],
    fight_start_ms: int,
    boss_damage_events: list[dict[str, Any]] = (),
    fixed_bounding_box: dict[str, float] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, float]]:
    """Merges DamageTaken + Healing (+ optionally boss-targeted DamageDone) events into a flat,
    time-sorted list of position samples, keeping only events that landed on a known actor and
    carried a position sample (WCL only samples resources roughly once/sec per actor, so not
    every event has one).

    boss_damage_events are DamageDone events targeting the fight's actual boss unit(s) (see
    bot.wcl_client.fetch_fight_boss_actors), letting the playback view plot the boss's own
    position too -- actor_lookup should map those actors' ids to `{"name": ..., "class": "Boss"}`
    so the frontend can render them as a distinct marker rather than a class-colored player dot.

    x/y are WCL's raw in-game world coordinates. fixed_bounding_box, if given, is used to
    normalize them into 0-100 percentages as-is -- callers should pass the window's own
    previously-calibrated box (see BossPositionWindow.bounding_box) once one exists, rather than
    deriving a fresh one per pull: an auto-fit-to-observed-movement box changes the effective
    zoom/framing pull to pull (whichever pull happened to have players range further apart looks
    more zoomed out), which fights against a fixed officer-uploaded map image sitting behind the
    dots -- the whole point of a static background is a single, stable coordinate frame. If no
    fixed_bounding_box is given (an as-yet-uncalibrated window), one is derived from this call's
    own samples via derive_bounding_box, for the caller to persist as that window's fixed box
    going forward. Confirmed against a live WCL replay that raw x maps directly onto screen-x,
    while raw y needs inverting to line up with a normal top-down map (screen-y increases the
    opposite way to raw y). Event timestamps are report-relative (as fetched); fight_start_ms
    converts them to fight-relative, matching the convention used for every other stored
    per-fight timestamp (see bot/cogs/logs.py's _relative_to_fight_start).
    """
    positioned_events = []
    for event in (*damage_events, *healing_events, *boss_damage_events):
        if "x" not in event:
            continue
        actor = actor_lookup.get(event.get("targetID"))
        if actor is None:
            continue
        positioned_events.append((event, actor))

    if not positioned_events:
        return [], fixed_bounding_box or {"minX": 0, "minY": 0, "maxX": 0, "maxY": 0}

    bounding_box = fixed_bounding_box or derive_bounding_box(
        [event["x"] for event, _ in positioned_events],
        [event["y"] for event, _ in positioned_events],
    )
    min_x, min_y, max_x, max_y = (
        bounding_box["minX"],
        bounding_box["minY"],
        bounding_box["maxX"],
        bounding_box["maxY"],
    )
    x_span = max_x - min_x
    y_span = max_y - min_y

    samples: list[dict[str, Any]] = []
    for event, actor in positioned_events:
        x_pct = ((event["x"] - min_x) / x_span * 100) if x_span else 50.0
        y_pct = ((max_y - event["y"]) / y_span * 100) if y_span else 50.0
        hp_pct = (
            round(event["hitPoints"] / event["maxHitPoints"] * 100)
            if event.get("maxHitPoints")
            else None
        )
        samples.append(
            {
                "timestamp_ms": event["timestamp"] - fight_start_ms,
                "player": actor["name"],
                "class": actor["class"],
                "x": x_pct,
                "y": y_pct,
                "hp_pct": hp_pct,
            }
        )
    samples.sort(key=lambda s: s["timestamp_ms"])
    return samples, bounding_box
