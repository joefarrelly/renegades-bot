"""Resolves a BossPositionWindow's configured phase indices into actual pull timestamps, and
turns raw WCL DamageTaken/Healing events into normalized player position samples for the
position-playback view in /logs/ (see web/routers/logs.py).

capture_position_window is called from bot/cogs/logs.py right after each pull is ingested, for
every BossPositionWindow configured on that boss, so /logs/ never makes a live WCL call from an
officer opening a pull's Positions tab; web/routers/logs.py:_capture_position_window is an
on-demand fallback for pulls ingested before this existed or a window added after its pull already
happened (see also scripts/backfill_position_captures.py).

Samples come from DamageTaken/Healing events (players) and DamageDone events targeting the fight's
actual boss unit(s) (bot/wcl_client.py:fetch_fight_boss_actors), all with `includeResources: true`
so WCL's periodic resource-bar sampling carries x/y/hitPoints. Confirmed that raw `x` maps
directly to screen-x while raw `y` needs inverting for a normal top-down map.

`ReportFight.phaseTransitions` (`{id, startTime}`) is what resolves an officer-defined
BossPositionWindow into an absolute timestamp per pull, so a window survives fights of variable
length. fetch_report_fights returns phaseTransitions on every fight in its one bulk per-report
query, so ingestion feeds it straight into capture_position_window rather than issuing a separate
fetch_fight_phase_data call per window; that call remains for callers without the bulk fetch in
hand (the /logs/ fallback, and bot/wcl_phases.py's nightly example-phases sync).

There is no way to auto-calibrate an uploaded map image against WCL's coordinates: WCL exposes no
map/floorplan imagery via the API at all, and Blizzard's own `UiMapAssignment` DB2 table
(browsable via wago.tools) doesn't reconcile with WCL's raw coordinate scale either -- confirmed
by cross-checking against the raw combat log's own advanced-logging position fields for the same
pull, where the two coordinate spaces don't share a consistent scale factor. Officers align them
by eye via drag/zoom in /settings/ instead (see BossPositionWindow).
"""

from typing import Any

import httpx

from bot.wcl_analysis import actors_from_player_details, build_actor_lookup
from bot.wcl_client import (
    fetch_fight_boss_actors,
    fetch_fight_phase_data,
    fetch_report_events,
)
from shared.models import BossPositionWindow, FightPositionCapture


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
_BOUNDING_BOX_TRIM_PCT = 0.02


def _trimmed_range(values: list[float]) -> tuple[float, float]:
    """Returns the 2nd/98th percentile of values rather than true min/max, so one outlier sample
    (a player kiting off, dying and walking back, briefly disconnecting) doesn't stretch the
    whole bounding box: the box is reused as a fixed reference for every future pull of this
    window (see BossPositionWindow.bounding_box), so a single bad sample in the calibrating pull
    would otherwise misframe every pull after it.
    """
    ordered = sorted(values)
    lo = ordered[round(_BOUNDING_BOX_TRIM_PCT * (len(ordered) - 1))]
    hi = ordered[round((1 - _BOUNDING_BOX_TRIM_PCT) * (len(ordered) - 1))]
    return lo, hi


def derive_bounding_box(xs: list[float], ys: list[float]) -> dict[str, float]:
    """Computes a padded, forced-square bounding box from a set of raw x/y coordinates.

    Forced square (the shorter axis is padded out to match the longer one, centered) since the
    playback view's SVG container is always square (`aspect-square`): a non-square box would
    make the dot grid's aspect ratio mismatch the container, silently distorting an
    officer-uploaded map image behind it.
    """
    min_x, max_x = _trimmed_range(xs)
    min_y, max_y = _trimmed_range(ys)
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
    position too: actor_lookup should map those actors' ids to `{"name": ..., "class": "Boss"}`
    so the frontend can render them as a distinct marker rather than a class-colored player dot.

    x/y are WCL's raw in-game world coordinates. fixed_bounding_box, if given, is used to
    normalize them into 0-100 percentages as-is: callers should pass the window's own
    previously-calibrated box (see BossPositionWindow.bounding_box) once one exists, rather than
    deriving a fresh one per pull: an auto-fit-to-observed-movement box changes the effective
    zoom/framing pull to pull (whichever pull happened to have players range further apart looks
    more zoomed out), which fights against a fixed officer-uploaded map image sitting behind the
    dots: the whole point of a static background is a single, stable coordinate frame. If no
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


async def capture_position_window(
    client: httpx.AsyncClient,
    token: str,
    report_code: str,
    wcl_fight_id: int,
    fight_id: int,
    player_details: dict | list,
    window: BossPositionWindow,
    phase_transitions: list[dict[str, Any]] | None = None,
) -> FightPositionCapture | None:
    """Fetches one (fight, window) pair's player/boss position samples from the live WCL API.

    Called from bot/cogs/logs.py right after a pull is ingested, for every BossPositionWindow
    configured on that boss, so /logs/ never makes a live WCL call just from an officer opening
    a pull's Positions tab. Also called on-demand from web/routers/logs.py as a fallback for
    pulls ingested before this existed, or a window added after its pull already happened.
    Returns None if the pull never reached the configured phase (wipe before that point, or an
    encounter with no phases).

    phase_transitions only depends on the fight, not the window: ingestion already has it for
    free from fetch_report_fights' bulk per-report query and passes it straight through here, so
    a boss with multiple windows doesn't refetch the same phase data once per window. Only
    fetched here (via fetch_fight_phase_data) when the caller doesn't already have it, i.e. the
    web fallback path above.
    """
    if phase_transitions is None:
        phase_data = await fetch_fight_phase_data(
            client, token, report_code, wcl_fight_id
        )
        phase_transitions = phase_data["phaseTransitions"] if phase_data else None
    if not phase_transitions:
        return None
    resolved = resolve_window_ms(
        phase_transitions,
        window.start_phase_id,
        window.start_offset_ms,
        window.end_phase_id,
        window.end_offset_ms,
    )
    if resolved is None:
        return None
    start_abs, end_abs = resolved
    # WCL's first phase transition always starts at the fight's own startTime (confirmed
    # against the live API), so it doubles as the fight-start reference needed to store
    # samples relative-to-fight-start, matching every other stored timestamp in this app.
    fight_start_abs = phase_transitions[0]["startTime"]

    damage_events = await fetch_report_events(
        client,
        token,
        report_code,
        "DamageTaken",
        start_abs,
        end_abs,
        include_resources=True,
    )
    healing_events = await fetch_report_events(
        client,
        token,
        report_code,
        "Healing",
        start_abs,
        end_abs,
        include_resources=True,
    )
    boss_actors = await fetch_fight_boss_actors(
        client, token, report_code, wcl_fight_id
    )
    boss_damage_events = (
        await fetch_report_events(
            client,
            token,
            report_code,
            "DamageDone",
            start_abs,
            end_abs,
            include_resources=True,
        )
        if boss_actors
        else []
    )

    boss_ids = {a["id"] for a in boss_actors}
    damage_events = [e for e in damage_events if e.get("fight") == wcl_fight_id]
    healing_events = [e for e in healing_events if e.get("fight") == wcl_fight_id]
    boss_damage_events = [
        e
        for e in boss_damage_events
        if e.get("fight") == wcl_fight_id and e.get("targetID") in boss_ids
    ]

    actors = actors_from_player_details(player_details)
    actor_lookup = build_actor_lookup(actors)
    actor_lookup.update(
        {a["id"]: {"name": a["name"], "class": "Boss"} for a in boss_actors}
    )
    samples, bounding_box = merge_position_samples(
        damage_events,
        healing_events,
        actor_lookup,
        fight_start_abs,
        boss_damage_events,
        fixed_bounding_box=window.bounding_box,
    )

    return FightPositionCapture(
        fight_id=fight_id,
        window_id=window.id,
        start_ms=start_abs - fight_start_abs,
        end_ms=end_abs - fight_start_abs,
        bounding_box=bounding_box,
        samples=samples,
    )
