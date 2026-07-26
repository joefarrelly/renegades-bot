"""Fetches SimulationCraft's own default per-class/spec profiles
(https://github.com/simulationcraft/simc, `profiles/<season>/`) -- theorycrafted reference
gear/talent setups with no real player attached, maintained by the SimC community. Officers paste
these directly into Raidbots' character-input box (in place of an Armory lookup) to run a genuine
spec-reference Droptimizer sim, rather than needing to find or use a real character.
"""

import re

import httpx

_API_BASE = "https://api.github.com/repos/simulationcraft/simc/contents/profiles"
# GitHub's REST API 403s any request with no User-Agent header.
_HEADERS = {"User-Agent": "renegades-bot", "Accept": "application/vnd.github+json"}
# The per-expansion season-folder naming convention isn't stable across expansions (confirmed:
# Dragonflight-era folders were "TierNN", the current Midnight-era ones are "MIDN"). Matching any
# letter-prefix + trailing number picks up every season folder present, whatever the convention.
#
# Deliberately fetches every matching folder rather than guessing which one is "current" -- the
# repo keeps the upcoming season's folder alongside the live one well before it ships (confirmed:
# "MID2" existed with 2 barely-started profiles while "MID1", the live season, already had 50),
# so "highest number" or "most files" are both real, not just theoretical, ways to guess wrong.
_SEASON_FOLDER_RE = re.compile(r"^[A-Za-z]+\d+$")
_SEASON_PREFIX_RE = re.compile(r"^[A-Za-z]+\d+_")


async def fetch_default_profiles(client: httpx.AsyncClient) -> list[dict]:
    """Returns [{filename, label, season, raw_text, source_url}, ...] for every season folder
    found in the repo (e.g. both the live season and an already-started upcoming one).
    """
    resp = await client.get(_API_BASE, headers=_HEADERS)
    resp.raise_for_status()
    season_folders = [
        entry["name"]
        for entry in resp.json()
        if entry["type"] == "dir" and _SEASON_FOLDER_RE.match(entry["name"])
    ]

    profiles = []
    for season in season_folders:
        resp = await client.get(f"{_API_BASE}/{season}", headers=_HEADERS)
        resp.raise_for_status()
        files = [entry for entry in resp.json() if entry["name"].endswith(".simc")]

        for entry in files:
            text_resp = await client.get(entry["download_url"], headers=_HEADERS)
            text_resp.raise_for_status()
            label = _SEASON_PREFIX_RE.sub("", entry["name"]).removesuffix(".simc")
            profiles.append(
                {
                    "filename": entry["name"],
                    "label": label.replace("_", " "),
                    "season": season,
                    "raw_text": text_resp.text,
                    "source_url": entry["html_url"],
                }
            )
    return profiles
