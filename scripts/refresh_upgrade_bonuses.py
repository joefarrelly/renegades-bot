#!/usr/bin/env python3
"""
Regenerates shared/upgrade_bonuses.json (the lookup behind shared/upgrade_tracks.py) from
Raidbots' public bonus data. Run once per season, when Blizzard adds a new set of upgrade-track
bonus ids, then commit the result.

Usage (from inside either container, or locally):
    python scripts/refresh_upgrade_bonuses.py [path/to/bonuses.json]

With no argument it downloads https://www.raidbots.com/static/data/live/bonuses.json (~1.7MB).
Keeps only the newest season's upgrade-track steps (e.g. Myth 3/6) plus the Venomforged bonuses
(tag "Ascendant Venomforged: <track>"), so the committed file stays small and the nightly sync has
no runtime dependency on Raidbots being up. The crafted Venomforged bonus (tag with no ": <track>"
suffix) is skipped on purpose: crafted items are excluded from upgrade counts.
"""

import json
import sys
from pathlib import Path

import httpx

BONUSES_URL = "https://www.raidbots.com/static/data/live/bonuses.json"
VENOMFORGED_TAG_PREFIX = "Ascendant Venomforged: "
OUTPUT = Path(__file__).resolve().parent.parent / "shared" / "upgrade_bonuses.json"


def _load(argv: list[str]) -> dict:
    if len(argv) > 1:
        return json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    resp = httpx.get(BONUSES_URL, timeout=60, follow_redirects=True)
    resp.raise_for_status()
    return resp.json()


def build_lookup(bonuses: dict) -> dict:
    """Upgrade-track steps for the newest season id present, keyed by bonus id, plus the
    Venomforged bonuses keyed by bonus id -> track name.
    """
    # Older expansions' upgrade entries carry no seasonId at all (~490 of them as of season 37).
    upgrades = {
        k: v["upgrade"]
        for k, v in bonuses.items()
        if "upgrade" in v and v["upgrade"].get("seasonId") is not None
    }
    if not upgrades:
        raise SystemExit(
            "No upgrade bonuses found: has Raidbots' bonuses.json format changed?"
        )
    season_id = max(u["seasonId"] for u in upgrades.values())
    steps = {
        k: {"track": u["name"], "level": u["level"], "max": u["max"]}
        for k, u in sorted(upgrades.items(), key=lambda kv: int(kv[0]))
        if u["seasonId"] == season_id
    }
    venomforged = {
        k: v["tag"].removeprefix(VENOMFORGED_TAG_PREFIX)
        for k, v in sorted(bonuses.items(), key=lambda kv: int(kv[0]))
        if (v.get("tag") or "").startswith(VENOMFORGED_TAG_PREFIX)
    }
    return {"season_id": season_id, "steps": steps, "venomforged": venomforged}


def main() -> None:
    lookup = build_lookup(_load(sys.argv))
    OUTPUT.write_text(json.dumps(lookup, indent=1) + "\n", encoding="utf-8")
    print(
        f"Wrote {OUTPUT.name}: season {lookup['season_id']}, {len(lookup['steps'])} upgrade "
        f"steps, {len(lookup['venomforged'])} Venomforged bonuses"
    )


if __name__ == "__main__":
    main()
