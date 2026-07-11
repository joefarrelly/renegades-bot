#!/usr/bin/env python3
"""
One-off CSV export of every real Terminate death currently in the database, for manual VOD
verification (ground truth "which marker actually landed"), one row per distinct landed-cast
event (simultaneous deaths from the same cast are grouped, not one row per player).

Usage (from inside the web/bot container):
    python scripts/export_terminate_deaths.py [output_path]

Defaults to terminate_deaths_review.csv at the repo root. Columns include both the old
(pre-redesign, whole-wave elimination) and new (per-cast) algorithm's guess side by side, plus a
blank "actual_marker" column to fill in after watching the VOD -- once enough rows are filled in,
this becomes a ground-truth set to check (or recalibrate) the new algorithm against, rather than
just comparing two guesses against each other.
"""

import asyncio
import csv
import io
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.orm import selectinload  # noqa: E402

from bot.wcl_analysis import terminate_add_context  # noqa: E402
from scripts.compare_terminate_resolution import (  # noqa: E402
    _mmss,
    legacy_terminate_add_context,
)
from shared.database import AsyncSessionLocal  # noqa: E402
from shared.models import Fight  # noqa: E402

DEFAULT_OUTPUT = Path(__file__).resolve().parent.parent / "terminate_deaths_review.csv"

# Blizzard's raid-target-marker icon order (SET_RAID_TARGET / RAID_TARGET_1..8), same order the
# app's own web/static/images/target-markers/{1..8}.png files use.
MARKER_NAMES = {
    1: "Star",
    2: "Circle",
    3: "Diamond",
    4: "Triangle",
    5: "Moon",
    6: "Square",
    7: "Cross",
    8: "Skull",
}


def _marker_cast(result: dict[str, Any] | None) -> tuple[str, str, str, str]:
    """(marker_name, cast_number, marker_alt_name, cast_alt_number) -- the same "marker + cast
    N" the Summary tab shows, so this can be read the same way without re-deriving it by eye.
    cast_number is kicks_landed + 1: this many kicks landed before the fatal, uninterrupted
    cast. "?" suffix means Interrupts/Buffs disagreed on the count for that marker
    (kicks_landed_uncertain).
    """
    if result is None or result.get("marker") is None:
        return "unresolved", "", "", ""

    def name(marker: int | None) -> str:
        return (
            MARKER_NAMES.get(marker, f"marker {marker}") if marker is not None else ""
        )

    def cast(kicks_landed: int | None, uncertain: bool) -> str:
        if kicks_landed is None:
            return ""
        return f"{kicks_landed + 1}{'?' if uncertain else ''}"

    return (
        name(result.get("marker")),
        cast(result.get("kicks_landed"), result.get("kicks_landed_uncertain", False)),
        name(result.get("marker_alt")),
        cast(
            result.get("kicks_landed_alt"), result.get("kicks_landed_uncertain", False)
        ),
    )


def _parse_mmss_to_seconds(value: str) -> int | None:
    """Excel silently reformats an "M:SS" cell (e.g. zero-pads to "01:13") the moment the sheet
    is opened and saved, so matching the raw string back up would silently drop a reviewer's
    filled-in rows -- parse to total seconds instead, which is format-independent.
    """
    parts = value.strip().split(":")
    if len(parts) != 2:
        return None
    try:
        minutes, seconds = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    return minutes * 60 + seconds


def _load_existing_review(path: Path) -> dict[tuple[str, str, int], dict[str, str]]:
    """Re-running this export recomputes old/new columns but must never blow away a reviewer's
    already-filled-in actual_marker/actual_cast/notes -- keyed by (report, pull, death second),
    the same identity used to build rows below.
    """
    if not path.exists():
        return {}
    existing: dict[tuple[str, str, int], dict[str, str]] = {}
    # Excel silently re-saves this file in Windows-1252 once a reviewer types a smart quote
    # (e.g. an apostrophe in a notes cell) -- fall back to it if the file isn't valid UTF-8.
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        text = path.read_text(encoding="cp1252")
    with io.StringIO(text) as f:
        for row in csv.DictReader(f):
            seconds = _parse_mmss_to_seconds(row.get("death_time_mmss", ""))
            if seconds is None:
                continue
            existing[(row["report_code"], row["pull_number"], seconds)] = {
                "actual_marker": row.get("actual_marker", ""),
                "actual_cast": row.get("actual_cast", ""),
                "notes": row.get("notes", ""),
            }
    return existing


async def main(output_path: Path) -> None:
    existing = _load_existing_review(output_path)

    async with AsyncSessionLocal() as session:
        fights = list(
            await session.scalars(
                select(Fight)
                .where(Fight.boss_name == "Midnight Falls")
                .options(selectinload(Fight.raw_events), selectinload(Fight.report))
                .order_by(Fight.report_id, Fight.pull_number)
            )
        )

    rows: dict[tuple, dict] = {}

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
            # Same landed cast kills every raider caught in it, but simultaneous deaths don't
            # always share one exact millisecond -- group by (fight, second), matching the
            # comparison script.
            key = (report.report_code, fight.wcl_fight_id, _mmss(death_ts))
            if key not in rows:
                rows[key] = {
                    "difficulty": fight.difficulty,
                    "pull_number": fight.pull_number,
                    "death_ts": death_ts,
                    "old": old_result,
                    "new": new_result,
                    "death_count": 0,
                }
            rows[key]["death_count"] += 1

    with output_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "report_code",
                "wcl_url",
                "difficulty",
                "pull_number",
                "death_time_mmss",
                "death_count",
                "old_marker",
                "old_cast",
                "old_marker_alt",
                "old_cast_alt",
                "new_marker",
                "new_cast",
                "new_marker_alt",
                "new_cast_alt",
                "actual_marker",
                "actual_cast",
                "notes",
            ]
        )
        for (report_code, wcl_fight_id, mmss), info in sorted(
            rows.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[1]["death_ts"])
        ):
            url = f"https://www.warcraftlogs.com/reports/{report_code}#fight={wcl_fight_id}"
            old_marker, old_cast, old_marker_alt, old_cast_alt = _marker_cast(
                info["old"]
            )
            new_marker, new_cast, new_marker_alt, new_cast_alt = _marker_cast(
                info["new"]
            )
            prior = existing.get(
                (report_code, str(info["pull_number"]), info["death_ts"] // 1000), {}
            )
            writer.writerow(
                [
                    report_code,
                    url,
                    info["difficulty"],
                    info["pull_number"],
                    mmss,
                    info["death_count"],
                    old_marker,
                    old_cast,
                    old_marker_alt,
                    old_cast_alt,
                    new_marker,
                    new_cast,
                    new_marker_alt,
                    new_cast_alt,
                    prior.get("actual_marker", ""),
                    prior.get("actual_cast", ""),
                    prior.get("notes", ""),
                ]
            )

    print(f"Wrote {len(rows)} row(s) to {output_path}")


if __name__ == "__main__":
    output = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_OUTPUT
    asyncio.run(main(output))
