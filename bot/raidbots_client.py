"""Fetches and parses Raidbots (https://www.raidbots.com) Droptimizer reports.

Every Droptimizer report is stored server-side, publicly readable with no auth, at
`https://www.raidbots.com/reports/{report_id}/data.json` -- there is no API to submit a sim
(confirmed: the only way to start one is Raidbots' own UI), so officers paste a finished report's
URL and this module ingests it.

Reports embed their own fully-resolved item and source data at `simbot.meta.itemLibrary`
(item id -> name/icon/itemLevel/sources) and `simbot.meta.instanceLibrary` (instance/encounter id
-> name), confirmed against real raid and Mythic+ (both combined-all-dungeons and per-dungeon)
reports to resolve every profileset item to an exact boss/dungeon name -- so parsing needs no
external static-data files or caching, just the one report payload.
"""

import re
from datetime import datetime, timezone

import httpx

REPORT_ID_RE = re.compile(r"report/([A-Za-z0-9]+)")
_ENCODED_ITEM_ID_RE = re.compile(r",id=(\d+)")

# Raidbots' sim.players[0].gear dict uses a couple of slot names that don't match the slugs used
# everywhere else (profileset result slots, RaiderCurrentGear, SLOT_ORDER) -- confirmed against a
# real report ("shoulders"/"wrists" vs "shoulder"/"wrist" elsewhere).
_GEAR_SLOT_ALIASES = {"shoulders": "shoulder", "wrists": "wrist"}

# The 5 armor slots a class 4/5-piece tier set can drop in -- confirmed real that Blizzard also
# assigns a non-null itemSetId to some non-tier items (e.g. a paired-ring bonus), so `itemSetId
# is not None` alone isn't enough to mean "this is the class tier set"; results.tier is only ever
# True for one of these 5 slots. Duplicated here rather than imported from web/routers/raid.py's
# TIER_SLOTS to keep this module free of any dependency on the web package.
_TIER_ARMOR_SLOTS = {"head", "shoulder", "chest", "hands", "legs"}


class ReportNotFoundError(Exception):
    """Raised when a Raidbots report doesn't exist or has expired (reports are only kept ~4
    weeks, confirmed via the `x-goog-expiration` response header on a live report)."""


class NotADroptimizerError(Exception):
    """Raised when the pasted report is a real Raidbots report but not a Droptimizer (e.g. a
    Quick Sim, Top Gear, or Stat Weights report)."""


def extract_report_id(url_or_id: str) -> str | None:
    """Accepts either a full Raidbots report URL or a bare report id."""
    value = url_or_id.strip()
    match = REPORT_ID_RE.search(value)
    if match:
        return match.group(1)
    if re.fullmatch(r"[A-Za-z0-9]+", value):
        return value
    return None


async def fetch_droptimizer_report(client: httpx.AsyncClient, report_id: str) -> dict:
    url = f"https://www.raidbots.com/reports/{report_id}/data.json"
    resp = await client.get(url, timeout=30)
    if resp.status_code == 404:
        raise ReportNotFoundError(
            "Report not found or expired -- Raidbots reports are only kept for about 4 weeks."
        )
    resp.raise_for_status()
    return resp.json()


def _resolve_source_label(item: dict, instance_lib: list[dict]) -> str:
    """Prefers a specific-boss source (instanceId != -1) over a dungeon-general one."""
    sources = item.get("sources", [])
    specific = [s for s in sources if s["instanceId"] != -1]
    general = [s for s in sources if s["instanceId"] == -1]

    for source in specific:
        instance = next(
            (i for i in instance_lib if i["id"] == source["instanceId"]), None
        )
        encounter = next(
            (
                e
                for e in (instance["encounters"] if instance else [])
                if e["id"] == source["encounterId"]
            ),
            None,
        )
        if instance and encounter:
            return f"{instance['name']} / {encounter['name']}"

    for source in general:
        instance = next(
            (i for i in instance_lib if i["id"] == source["encounterId"]), None
        )
        if instance:
            return f"{instance['name']} (general)"

    return "Unknown source"


def _prettify_gear_name(snake_name: str) -> str:
    """Fallback display name for a currently-equipped item that isn't in itemLibrary (confirmed
    real: an equipped item not part of the content this report tested, e.g. an older-tier crafted
    piece, has no itemLibrary entry at all) -- title-cases Raidbots' snake_case internal name.
    """
    return snake_name.replace("_", " ").title()


def _currently_equipped_results(
    data: dict, item_lib: dict[int, dict], instance_lib: list[dict], baseline_dps: float
) -> list[dict]:
    """Adds one candidate per equipped slot representing "keep this slot exactly as-is" -- the
    profileset results never include this (confirmed real: cross-referencing a raider's actual
    equipped item ids against their own report's results turns up zero matches, since Droptimizer
    only tests *swaps*), so without this the currently-equipped item could never be ranked as the
    top pick even when it genuinely is the best option for that slot (e.g. a tier piece whose
    4-set bonus outweighs every non-tier alternative). Mirrors Raidbots' own report page, which
    shows a "Current Gear" row inline at this same baseline_dps in every slot's ranked list.
    """
    results = []
    gear = data["sim"]["players"][0].get("gear", {})
    for gear_slot, entry in gear.items():
        if not entry:
            continue
        match = _ENCODED_ITEM_ID_RE.search(entry.get("encoded_item", ""))
        if not match:
            continue
        item_id = int(match.group(1))
        slot = _GEAR_SLOT_ALIASES.get(gear_slot, gear_slot)
        item = item_lib.get(item_id)
        results.append(
            {
                "item_id": item_id,
                "name": item["name"] if item else _prettify_gear_name(entry["name"]),
                "icon": item.get("icon") if item else None,
                "item_level": entry.get("ilevel"),
                "slot": slot,
                "dps": baseline_dps,
                "source_label": (
                    _resolve_source_label(item, instance_lib)
                    if item
                    else "Currently equipped"
                ),
                "two_handed": bool(item and item.get("inventoryType") == 17),
                "tier": bool(item and item.get("itemSetId") is not None)
                and slot in _TIER_ARMOR_SLOTS,
                "is_current": True,
            }
        )
    return results


def _active_hero_subtree_id(raw_form: dict) -> int | None:
    """Returns the active hero-talent tree id (e.g. Voidweaver vs Archon for Shadow Priest) from
    `character.talentLoadouts[].talents.activeSubtrees` -- present on every report regardless of
    whether the character came from an armory lookup or a pasted SimC profile (confirmed real on
    both), since Raidbots resolves either input into the same internal talent-loadout format
    before simming, and a spec-reference profile always simulates one specific hero tree even
    when its own filename doesn't say which. Used to prefer a spec-reference sim whose hero tree
    actually matches a raider's own (see DroptimizerSim.hero_subtree_id).
    """
    loadouts = raw_form.get("character", {}).get("talentLoadouts", [])
    active = next((lo for lo in loadouts if lo.get("active")), None)
    if active is None:
        active = loadouts[0] if loadouts else None
    if active is None:
        return None
    subtrees = active.get("talents", {}).get("activeSubtrees", [])
    return subtrees[0] if subtrees else None


def parse_droptimizer_report(data: dict) -> dict:
    """Returns a dict of everything DroptimizerSim needs, with `results` fully resolved to
    real item name/icon/item_level/source_label. Raises NotADroptimizerError if the report isn't
    a Droptimizer.
    """
    raw_form = data["simbot"]["meta"]["rawFormData"]
    if raw_form.get("type") != "droptimizer":
        raise NotADroptimizerError(
            f"That report is a {raw_form.get('type', 'unknown')}, not a Droptimizer."
        )

    difficulty = raw_form.get("droptimizer", {}).get("difficulty", "")
    if difficulty.startswith("raid-"):
        source = "raid"
    elif difficulty.startswith("dungeon-"):
        source = "mythicplus"
    elif difficulty.startswith("profession"):
        # Confirmed against a real report: difficulty="professionMidnightEpic-285", and its
        # instanceLibrary entry's "encounters" are actual profession names (Blacksmithing,
        # Tailoring, ...) rather than bosses/dungeons -- _resolve_source_label needs no special
        # handling for this, it already resolves whatever the instance/encounter names are.
        source = "crafted"
    else:
        source = "raid"

    # Raidbots offers more than one loot track within a single source -- confirmed real:
    # difficulty="raid-mythic" vs "raid-voidforged-myth" for raid; "dungeon-mythic10" vs
    # "dungeon-mythic-weekly10" vs "dungeon-voidforged-myth" for M+; "professionMidnightEpic-285"
    # vs "-295" for crafted (different named catalyst tiers). Two sims of the same source but a
    # different track must NOT replace each other on ingest, or one gets silently lost.
    #
    # `publicTitle`'s bullet-separated segments were tried first but rejected: confirmed real
    # that its *last* segment is sometimes a boss-kill-progress suffix ("Myth 6/6") that changes
    # week to week rather than identifying the track, which would have made a re-run of the same
    # track accumulate as a new "track" instead of cleanly replacing the old one. `difficulty`
    # itself has no such instability -- it's the same structured field already used for `source`
    # above -- so it's used verbatim as the track identifier instead of trying to derive a
    # display label from free text.
    track = difficulty

    meta = data["simbot"]["meta"]
    item_lib = {item["id"]: item for item in meta.get("itemLibrary", [])}
    instance_lib = meta.get("instanceLibrary", [])
    baseline_dps = data["sim"]["players"][0]["collected_data"]["dps"]["mean"]

    # Only meaningful for source="mythicplus": we sim each of the 8 current-season dungeons
    # individually (Raidbots' combined "All Dungeons" option requires Premium), and `track`
    # alone (`dungeon-mythic-weekly10`/`dungeon-voidforged-myth`) doesn't distinguish which one
    # was simmed -- confirmed real that `rawFormData.droptimizer.encounter` is a Blizzard journal
    # encounter id resolving to the real dungeon name via instanceLibrary, and is -1 for a raid/
    # crafted sim or a hypothetical combined M+ report, so `dungeon` stays None in both of those.
    dungeon = None
    encounter_id = raw_form.get("droptimizer", {}).get("encounter", -1)
    if source == "mythicplus" and encounter_id != -1:
        for instance in instance_lib:
            match = next(
                (
                    e["name"]
                    for e in instance.get("encounters", [])
                    if e["id"] == encounter_id
                ),
                None,
            )
            if match:
                dungeon = match
                break

    # Only meaningful for source="raid" -- see DroptimizerSim.raid_instance_id. -91 is Raidbots'
    # sentinel for the combined "Season N Raids" source tile; a raid simmed via its own separate
    # tile (confirmed real for a raid added mid-season, not yet folded into that combined tile)
    # reports its real positive Blizzard instance id here instead.
    raid_instance_id = (
        raw_form.get("droptimizer", {}).get("instance") if source == "raid" else None
    )

    results = []
    for entry in data["sim"]["profilesets"]["results"]:
        fields = entry["name"].split("/")
        item_id = int(fields[3])
        slot = fields[6]
        item = item_lib.get(item_id)
        if item is None:
            continue
        results.append(
            {
                "item_id": item_id,
                "name": item.get("name", "Unknown item"),
                "icon": item.get("icon"),
                "item_level": item.get("itemLevel"),
                "slot": slot,
                "dps": entry["mean"],
                "source_label": _resolve_source_label(item, instance_lib),
                # Blizzard inventoryType 17 = two-handed weapon (confirmed against a real
                # itemLibrary entry) -- a two-handed main_hand pick occupies the off_hand slot
                # too, so BIS display needs to know not to show an independent off-hand item
                # alongside it.
                "two_handed": item.get("inventoryType") == 17,
                # Non-null itemSetId isn't unique to the class tier set (confirmed real: some
                # non-tier items, e.g. a paired-ring bonus, also carry one), so this is also
                # restricted to the 5 armor slots the tier set can actually drop in -- since
                # Droptimizer only ever tests one slot swap at a time against the currently
                # equipped baseline, its per-slot DPS numbers don't know whether the *set* of
                # independently-best picks across head/shoulder/chest/hands/legs would actually
                # keep the class's 4-set bonus, so BIS display flags this separately.
                "tier": item.get("itemSetId") is not None and slot in _TIER_ARMOR_SLOTS,
                "is_current": False,
            }
        )
    results.extend(
        _currently_equipped_results(data, item_lib, instance_lib, baseline_dps)
    )

    return {
        "wow_class": data["simbot"]["charClass"],
        "spec": data["simbot"]["spec"],
        "source": source,
        "track": track,
        "dungeon": dungeon,
        "raid_instance_id": raid_instance_id,
        "character_name": raw_form["character"]["name"],
        "hero_subtree_id": _active_hero_subtree_id(raw_form),
        "baseline_dps": baseline_dps,
        "simmed_at": datetime.fromtimestamp(
            data["simbot"]["date"] / 1000, tz=timezone.utc
        ),
        "results": results,
    }
