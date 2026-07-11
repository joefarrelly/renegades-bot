#!/usr/bin/env python3
"""
One-off comparison of the old whole-wave-elimination Terminate marker resolution against the
new per-cast resolution (bot.wcl_analysis.terminate_add_context), across every real Terminate
death currently in the database.

Usage (from inside the web/bot container):
    python scripts/compare_terminate_resolution.py

Prints one line per Terminate death where the two disagree, with a Warcraft Logs report link and
mm:ss into the pull so results can be checked against a VOD. `legacy_terminate_add_context` below
is a frozen copy of the pre-redesign algorithm (whole-wave elimination, no per-cast replay) kept
only for this one-off comparison -- not imported from bot.wcl_analysis, which now only has the
new version.
"""

import asyncio
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.orm import selectinload  # noqa: E402

from bot.wcl_analysis import WAVE_START_CLUSTER_MS, terminate_add_context  # noqa: E402
from shared.database import AsyncSessionLocal  # noqa: E402
from shared.models import Fight  # noqa: E402


def legacy_terminate_add_context(
    termination_matrix_buffs: list[dict[str, Any]],
    termination_matrix_casts: list[dict[str, Any]],
    termination_matrix_interrupts: list[dict[str, Any]],
    death_ts: int,
) -> dict[str, Any] | None:
    """Frozen copy of the whole-wave elimination algorithm this session replaced."""
    if not termination_matrix_buffs:
        return None

    buffs = sorted(termination_matrix_buffs, key=lambda e: e["timestamp"])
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

    buffs_before_death = [e for e in wave_buffs if e["timestamp"] <= death_ts]
    cleared_events = [e for e in buffs_before_death if e["type"] == "removebuff"]
    if total_adds - len(cleared_events) <= 0:
        return None
    cleared_markers = {
        e["targetMarker"] for e in cleared_events if e.get("targetMarker") is not None
    }

    def markers_in(events: list[dict[str, Any]], field: str) -> set[int]:
        return {e[field] for e in events if e.get(field) is not None}

    all_markers = (
        markers_in(wave_buffs, "targetMarker")
        | markers_in(wave_casts, "sourceMarker")
        | markers_in(wave_interrupts, "targetMarker")
    )
    candidate_markers = sorted(all_markers - cleared_markers)
    if not candidate_markers:
        return None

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

    if len(candidate_markers) > 2:
        return {"wave": wave_index + 1, "marker": None, "marker_alt": None}

    if len(candidate_markers) == 1:
        marker = candidate_markers[0]
        kicks_landed, uncertain = kicks_landed_for(marker)
        return {
            "wave": wave_index + 1,
            "marker": marker,
            "marker_alt": None,
            "kicks_landed": kicks_landed,
            "kicks_landed_uncertain": uncertain,
        }

    a, b = candidate_markers
    last_a, last_b = last_seen_before_death(a), last_seen_before_death(b)
    likely, other = (
        (a, b)
        if last_b is None or (last_a is not None and last_a >= last_b)
        else (b, a)
    )
    kicks_landed, uncertain = kicks_landed_for(likely)
    return {
        "wave": wave_index + 1,
        "marker": likely,
        "marker_alt": other,
        "kicks_landed": kicks_landed,
        "kicks_landed_uncertain": uncertain,
    }


def _fmt(result: dict[str, Any] | None) -> str:
    if result is None:
        return "None (no wave)"
    if result["marker"] is None:
        return f"wave {result['wave']}: unresolved (3+)"
    alt = f" (alt {result['marker_alt']})" if result.get("marker_alt") else ""
    return f"wave {result['wave']}: marker {result['marker']}{alt}"


def _mmss(ms: int) -> str:
    total_seconds = ms // 1000
    return f"{total_seconds // 60}:{total_seconds % 60:02d}"


async def main() -> None:
    async with AsyncSessionLocal() as session:
        fights = list(
            await session.scalars(
                select(Fight)
                .where(Fight.boss_name == "Midnight Falls")
                .options(selectinload(Fight.raw_events), selectinload(Fight.report))
                .order_by(Fight.report_id, Fight.pull_number)
            )
        )

    total_deaths = 0
    agree = 0
    disagree = 0
    old_unresolved_new_resolved = 0
    new_unresolved_old_resolved = 0
    grouped: dict[tuple, dict] = {}

    for fight in fights:
        raw = fight.raw_events
        if raw is None or not raw.termination_matrix_buffs:
            continue
        report = fight.report
        terminate_deaths = [
            d
            for d in (raw.deaths or [])
            if d.get("killing_ability_name") == "Terminate"
        ]
        for death in terminate_deaths:
            death_ts = death["timestamp"]
            old_result = legacy_terminate_add_context(
                raw.termination_matrix_buffs,
                raw.termination_matrix_casts,
                raw.termination_matrix_interrupts,
                death_ts,
            )
            new_result = terminate_add_context(
                raw.termination_matrix_buffs,
                raw.termination_matrix_casts,
                raw.termination_matrix_interrupts,
                death_ts,
            )
            total_deaths += 1

            old_marker = old_result["marker"] if old_result else None
            new_marker = new_result["marker"] if new_result else None
            if old_marker == new_marker:
                agree += 1
                continue

            disagree += 1
            if old_marker is None and new_marker is not None:
                old_unresolved_new_resolved += 1
            if new_marker is None and old_marker is not None:
                new_unresolved_old_resolved += 1

            # Same landed cast kills every raider caught in it, but simultaneous deaths don't
            # always share one exact millisecond (same reasoning as WAVE_START_CLUSTER_MS) --
            # group by (fight, second) so one Terminate hit isn't printed once per player.
            key = (report.report_code, fight.wcl_fight_id, _mmss(death_ts))
            if key not in grouped:
                grouped[key] = {
                    "pull_number": fight.pull_number,
                    "death_ts": death_ts,
                    "old": old_result,
                    "new": new_result,
                    "players": [],
                }
            grouped[key]["players"].append(death.get("targetID"))

    for (report_code, wcl_fight_id, mmss), info in sorted(
        grouped.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[1]["death_ts"])
    ):
        url = f"https://www.warcraftlogs.com/reports/{report_code}#fight={wcl_fight_id}"
        print(
            f"[{report_code} pull {info['pull_number']} @ {mmss}] "
            f"({len(info['players'])} death(s))\n"
            f"    OLD: {_fmt(info['old'])}  NEW: {_fmt(info['new'])}\n"
            f"    {url}"
        )

    print(
        f"\n{total_deaths} Terminate death(s) checked ({len(grouped)} distinct landed-cast "
        f"event(s) disagreed), {agree} agree, {disagree} disagree "
        f"({old_unresolved_new_resolved} old-unresolved-now-resolved, "
        f"{new_unresolved_old_resolved} newly-unresolved-was-resolved)."
    )


if __name__ == "__main__":
    asyncio.run(main())
