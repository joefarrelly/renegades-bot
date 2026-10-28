"""/raid/ -- officer-facing raid planning and loot council, tabbed client-side (same pattern as
/settings/): Upcoming Raids (default), Roster, BIS, Boss Loot, and (super admin only) NSRT.

NSRT tab
--------
v1/groundwork only: a boss+difficulty picker (`_nsrt_context`) over the current season's bosses,
no note builder yet -- the eventual goal is a visual cooldown-assignment builder exporting to the
same in-game NSRT note format `BossAssignmentNote`/`bot/assignment_notes.py` already parses on the
read side (see /logs/bosses/<boss>/<difficulty>'s "Add assignments" panel). Gated on the *real*
identity (`web/deps.py:get_real_user`), not the effective/impersonated one, same as /admin/'s own
nav link and route dependencies -- an impersonating super admin sees exactly what the impersonated
officer would see, tab included. `_nsrt_context` is only computed when that check passes, so it
costs nothing on every other officer's page load.

A single "Sync from wowaudit" button sits outside the tabs, next to the page title
(`POST /raid/sync-all`), running both the raid-day sync (`_sync_raids`) and the roster sync
(`_sync_roster`) in one request against one shared `httpx.AsyncClient` and toasting a combined
result. All mutating actions redirect with a flash message (`_err`/`_ok`, `?msg=`/`&type=success`)
shown as a toast by base.html's shared `showToast`, rather than an in-page banner.

Upcoming Raids tab
------------------
Two-column list of the next 2 upcoming raid days pulled from wowaudit (`WowAuditRaid`), each with
a "Detailed view" link (`/raid/{id}`) and a per-raider x per-boss selection table (raider, role,
check/cross per enabled boss).

`/raid/<id>` is a per-boss in-game-style raid frame: a fixed 4x5 grid of the selected 20
(class-colored background, shield/cross glyphs next to Tank/Heal names, empty dashed slots if
under 20 are selected) plus a "Benched" chip list underneath, two boss cards per row in the order
set by `WowAuditRaid.boss_order`/`Boss.order`, with up/down reorder arrows per card
(`POST /raid/<id>/boss-order`). A "Swaps between bosses" section at the top shows who's subbed out
(red minus) and in (green plus) between each consecutive boss in that order.

Roster tab
----------
Active raiders by default (toggle to show inactive too), with an inline role selector per raider
plus an inline Sim Spec selector (`Raider.sim_spec`, options from
`shared/class_data.py:CLASS_SPECS` filtered to that raider's `wow_class`, same
auto-submit-on-change pattern as role). The sidebar shows composition, armor type and tier token
breakdowns computed over all active raiders regardless of the toggle.

The roster half of the sync pulls `GET /v1/characters` and upserts `Raider` by `character_name`
(creating new rows with a class-default role, updating `realm_slug`/`wow_class`/`is_active` on
existing ones), then deactivates (`is_active=False`, `discord_id` cleared) any active `Raider` no
longer present in wowaudit's tracked roster: wowaudit's character list is treated as the real
source of truth for who's on the roster, so there's no manual Deactivate action.

Linked raiders show their Discord tag (`Raider.discord_tag`, cached rather than looked up live:
`GET /users/{id}` shares a low-limit rate bucket that firing one request per linked raider on
every page load tripped past ~10 linked raiders) rather than just "Linked". It's set immediately
at link time from the candidate/verification lookup already made (no extra call) and refreshed
nightly from the bot's own gateway member cache by a dedicated loop separate from the
Blizzard/WCL 1am sync (`bot/discord_tags.py:sync_discord_tags`, `bot/cogs/sync_discord_tags.py`,
1:10am UTC).

Unlinked raiders get a "Link via feedback channel" button (`POST /raid/roster/{id}/link-discord`,
`web/discord_client.py:find_feedback_channel_candidates`) finding the single non-bot,
non-officer Discord member with access to that raider's channel under the `Feedbacks` category
(matched by channel name, the same detection the old `/sync_roster` command used, now run as
one-off Discord REST calls with the bot token instead of over the bot's gateway cache). Ambiguous
results (0 candidates, 2+ candidates, or no matching channel) redirect back with
`?open_picker={raider_id}` set instead, opening an inline picker for that raider row listing every
non-bot, non-officer member with access to *any* Feedbacks channel who isn't already linked to
another raider (`find_unclaimed_feedback_members`, deduped by member since one person can have
access to more than one channel; fetched server-side in `_index_context` only when `open_picker`
is set, not on every page load). Picking one and submitting
(`POST /raid/roster/{id}/link-discord-pick`) links it after re-checking it's still unclaimed;
"Cancel" just links back to /raid/ with no query param. Unlink is the only per-row action, since
wowaudit sync now owns activation state and there's no character-reassignment path to protect
against.

BIS tab
-------
Best-in-slot loot council view built from ingested `DroptimizerSim` rows (`_bis_context`) and, for
healers, `QeUpgradeFinderSim` rows (`_healer_bis_context`). An "Add a sim" card feeds one
report-URL paste form (`POST /raid/bis/ingest`, `data-fetch`) accepting either a Raidbots
Droptimizer report URL or a QE Live Upgrade Finder report URL, dispatched by domain: no manual
source/tier fields, everything is auto-detected from the pasted report
(`bot/raidbots_client.py`); a report whose character doesn't match a rostered raider is rejected
rather than stored. A per-raider chip selector (same pattern as /logs/'s Player tab) shows one card
per raider; DPS and healer chips share one merged, alphabetically sorted bar
(`_index_context`'s `bis_chips`) rather than a separate Healers section, since a raider is either
DPS or healer and never both. Current gear (from `RaiderCurrentGear`, the 2-hourly Blizzard sync)
always renders even for a raider with no ingested sim yet: the own-sim column just shows "-" and
the check/cross stays unresolved (no data to compare against, not a false "missing") until a sim
exists for them.

Current gear's check/cross is a pure dps-threshold comparison (`BIS_MATCH_THRESHOLD_PCT = 0.05`,
i.e. within 0.05% dps of the real top pick from this raider's own sim counts as a match), not "is
it tier" or "is it in an arbitrary top-3 list": a tier slot's #2/#3 pick can trail the #1 pick by
several percent purely from the 4-set bonus breaking on the swap, which a naive top-3 check would
wrongly treat as an equally good alternative. The own-sim column shows each slot's top 3 distinct
candidates (deduped by item, `_top_bis`/`_rank_candidates`) rather than one single "the" pick,
each showing its resolved boss/dungeon source, whether it's the top pick or how far behind (dps
and %, red), and how it compares to the raider's actual current-gear baseline (green/red/yellow
for upgrade/downgrade/unchanged). Ring/trinket duplicate-slot conflicts and
two-handed-weapon-vs-offhand suppression are resolved automatically.

Tier-slot picks are flagged with a "tier" badge, and a per-card note shows "Own sim: N/5 tier
pieces" as a manual sanity check, since Droptimizer only ever tests one slot swap at a time and
can't verify that a *set* of independently-best picks actually keeps the class's 4-set bonus. A
non-null itemSetId isn't unique to the class tier set (confirmed real: some non-tier items, e.g. a
paired-ring bonus, also carry one), so the "tier" flag is restricted to the 5 armor slots the tier
set can actually drop in (head/shoulder/chest/hands/legs) at the source -- both in
`bot/raidbots_client.py` (Droptimizer results) and `bot/blizzard.py:fetch_character_equipment`
(the 2-hourly current-gear sync) -- so the same fix applies to both the sim candidates and the
Current Gear column. Whether a currently-equipped item's `is_current` entry resolves `tier`
correctly also depends on that specific report's own itemLibrary happening to include it:
confirmed real that a narrow report (e.g. one of the individually-simmed Mythic+ dungeons) doesn't
embed data for a raid tier piece equipped from an unrelated source, so `_rank_candidates`
cross-references tier status across *all* of a raider's sims (a fixed fact about the item, unlike
baseline_dps) rather than only trusting whichever sim was simmed most recently.

Every dps/rank number on the card (`own_baseline_dps` and everything derived from it) is anchored
to whichever sim was most recently run, not to today's live gear, so it goes stale the moment a
raider's gear changes without a re-sim. A per-slot "changed since sim" badge
(`gear_changed_since_sim`) flags this by comparing today's live item id (`RaiderCurrentGear`)
against the `is_current` entry's item id from that same latest sim, firing only once a sim exists
and actually resolved an `is_current` entry for that slot; a raider-level summary line above the
grid counts how many slots are affected when at least one is. For healers the same badge instead
compares live `RaiderCurrentGear` against `QeGearSnapshot.gear_signature` (the gear actually
submitted the last time their QE Live run succeeded), since QE Live's candidate list never records
what was equipped at run time the way Droptimizer's `is_current` entries do.

A collapsed "Sim & sync details" section per card (default closed) shows when current gear was
last synced, and a simmed-at timestamp per source/track for the raider's own sims, sorted
alphabetically by (source, track, dungeon) and, for Mythic+ sims, labeled with which of the 8
dungeons was simmed (`DroptimizerSim.dungeon`, since `track` alone doesn't distinguish that), each
linking to the underlying Raidbots report
(`https://www.raidbots.com/simbot/report/{report_id}`) with a note that the link stops working
after Raidbots' own ~4-week retention window. `POST /raid/bis/{id}/delete` removes a stale
ingested sim; "Refresh Gear" (`POST /raid/roster/{id}/refresh-gear`) forces an immediate Blizzard
armory refresh for one raider rather than waiting for the next nightly cycle.

Healer cards use `HEALER_SLOT_ORDER`, mirroring DPS's `SLOT_ORDER` exactly, including showing
finger1/finger2 and trinket1/trinket2 as separate cards: QE Live itself only ever gives one shared
"finger"/"trinket" candidate pool per raider (`_HEALER_QE_SLOT` maps both physical slots to it),
so the two cards rank the *same* real candidates but each merges in only its own physical slot's
currently-equipped item as a synthetic `perc_diff=0.0`/`is_current=True` entry (QE has no built-in
"keep as-is" candidate the way Droptimizer does). An `is_bis` tag (within
`BIS_MATCH_THRESHOLD_PCT` of that slot's own best genuine `perc_diff`, same idea as
`_bis_item_ids_for_slot`) marks which of a slot's real candidates count as the actual BIS pick
rather than merely "a real upgrade": this tab's ranked list still shows every real candidate (up
to `HEALER_BIS_TOP_N`) regardless, and only Boss Loot uses `is_bis` to decide what's worth
surfacing.

Boss Loot tab
-------------
Reverses the BIS tab's question: which raiders still need each drop. See `_boss_loot_context` for
why there's no season filter. Lists every configured `Tier` (all seasons at once, in practice just
the current one right after a purge) and, below that, a "Mythic+ Dungeons" section listing each
dungeon, showing only items that are a genuine upgrade for at least one raider's own ingested sim.
Each boss card splits into independent Mythic and Heroic sub-buckets (`track == "raid-heroic"` for
the latter), each with its own "N Mythic/Heroic BIS pieces" badge (badge and sub-bucket omitted
entirely when that track has zero pieces): ranked as two entirely separate per-raider BIS lists
rather than one merged list, so a Heroic item only surfaces if it's still a real upgrade over a
raider's actual current gear, not merely because it scores below something Mythic-track. Healer
(QE Live) items aren't difficulty-tagged and only ever merge into the Mythic sub-bucket.

An Expand all/Collapse all button pair sits above the tier list, toggling every
`.boss-loot-details` `<details>` on the tab at once; every boss/dungeon card is a collapsible
`<details open>` (same chevron-rotate convention as /logs/'s death timeline). Items within a
boss/dungeon section are sorted by `_item_max_upgrade_pct` (the biggest dps/HPS % gain the item is
for any of its listed raiders) descending, not by raider count. A DPS item and a healer item
sharing the same real `item_id` (e.g. a shared trinket) are merged into one card by
`_merge_duplicate_items`, with `item.raiders` itself sorted the same way and each entry carrying
its own `kind` (`"dps"`/`"healer"`) rather than the card as a whole.

Backfilling a raid added mid-season into this view needs its own `DroptimizerJob` if Raidbots
hasn't folded it into the combined "Season N Raids" source tile yet -- see
`DroptimizerSim.raid_instance_id` for why the two sims have to coexist rather than one silently
replacing the other.
`scripts/run_raidbots_sims.py`'s `job <job_key>` mode runs just one job type against every
active/Discord-linked/non-DPS-excluded raider, for backfilling a newly added job across the roster
without re-simming everything else.
"""

from collections import Counter
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from itertools import pairwise
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from bot.blizzard import get_token
from bot.cogs.sync_kills import sync_raider_gear_and_profile
from bot.qe_automation import (
    QeReportNotFoundError,
    QeSimFailedError,
    annotate_tier,
    extract_qe_report_id,
    fetch_qe_report_summary,
    scrape_report_by_id,
)
from bot.raidbots_client import (
    NotADroptimizerError,
    ReportNotFoundError,
    extract_report_id,
    fetch_droptimizer_report,
    parse_droptimizer_report,
)
from shared.app_settings import get_app_settings
from shared.class_data import ARMOR_TYPE, CLASS_DEFAULT_ROLE, CLASS_SPECS, TIER_TOKEN
from shared.season_resolution import current_season
from shared.models import (
    Boss,
    DroptimizerSim,
    QeGearSnapshot,
    QeUpgradeFinderSim,
    Raider,
    RaiderCurrentGear,
    Tier,
    WowAuditRaid,
)
from web.deps import get_real_user, get_session, require_officer
from web.discord_client import (
    find_feedback_channel_candidates,
    find_unclaimed_feedback_members,
)
from web.wowaudit_client import (
    fetch_characters,
    fetch_raid_detail,
    fetch_upcoming_raids,
    slugify_realm,
)

router = APIRouter(prefix="/raid", dependencies=[Depends(require_officer)])
templates = Jinja2Templates(directory="web/templates")


def _err(url: str, msg: str) -> str:
    return f"{url}?msg={quote(msg)}"


def _ok(url: str, msg: str) -> str:
    return f"{url}?msg={quote(msg)}&type=success"


async def _unclaimed_candidates(session: AsyncSession) -> list[dict]:
    linked_ids = set(
        await session.scalars(
            select(Raider.discord_id).where(Raider.discord_id.is_not(None))
        )
    )
    async with httpx.AsyncClient(timeout=15) as client:
        return await find_unclaimed_feedback_members(
            client, linked_ids, include_officers=True
        )


def _discord_cell_fragment(
    raider: Raider,
    show_picker: bool,
    unclaimed_candidates: list[dict],
    toast: str | None = None,
    toast_type: str | None = None,
) -> JSONResponse:
    """Renders the roster Discord-link cell (see raid/_discord_cell.html) as a JSON fragment for
    the shared data-fragment-target ajax pattern: used by link_discord/link_discord_pick/
    close_discord_cell instead of a full-page redirect, since a link action only ever needs to
    change one raider's row. Also patches the Unlink button cell (raid/_unlink_cell.html) via
    `extra_fragments`: that cell's only condition is raider.discord_id, same as this one's, so
    it goes stale (no Unlink button appears) the moment a raider gets linked through the picker
    if it isn't refreshed alongside the Discord cell itself.
    """
    html = templates.get_template("raid/_discord_cell.html").module.render_discord_cell(
        raider, show_picker, unclaimed_candidates
    )
    unlink_html = templates.get_template(
        "raid/_unlink_cell.html"
    ).module.render_unlink_cell(raider)
    body: dict[str, Any] = {
        "html": html,
        "extra_fragments": {f"#actions-cell-{raider.id}": unlink_html},
    }
    if toast:
        body["toast"] = toast
        body["toast_type"] = toast_type
    return JSONResponse(body)


VALID_ROLES = {"tank", "healer", "ranged", "melee"}

# The guild raids Wed/Thu: pulling the next 2 upcoming raid days covers exactly one raid week.
UPCOMING_RAID_DAYS = 2

# wowaudit's own per-character role (Tank/Heal/Ranged/Melee), display order for the lineup table.
ROLE_ORDER = {"Tank": 0, "Heal": 1, "Melee": 2, "Ranged": 3}

# Mythic raid size: the in-game raid frame this view mirrors is a fixed 4x5 grid regardless of
# how many are actually selected, so unfilled slots render as empty rather than the grid shrinking.
RAID_FRAME_SIZE = 20

# The 5 armor slots a class tier set can drop in: 4 of these 5 are needed for the 4-set bonus.
TIER_SLOTS = ["head", "shoulder", "chest", "hands", "legs"]

# How close (as a percentage behind that slot's own top pick) a candidate has to be to count as
# a genuinely viable alternative for the "current gear matches BIS" check: e.g. two items 0.02%
# apart are both fine, but a tier slot's #2 pick trailing #1 by several percent (the 4-set bonus
# breaking on the swap) is a real downgrade, not an equally-good option just because it's "top 3".
BIS_MATCH_THRESHOLD_PCT = 0.05

# Below this, a candidate's gain over current gear rounds to "+0.00%" on screen: sim noise
# (run-to-run RNG/fight-style drift), not a real, actionable upgrade. Used by both the DPS side
# (_raider_slot_bis_entries's is_covered check) and the healer side (_healer_bis_context's
# genuine_raw filter) to keep the Boss Loot tab from listing a raider as "needing" an item that's
# a wash with what they already have.
NEGLIGIBLE_UPGRADE_PCT = 0.005

# finger1/finger2 and trinket1/trinket2 are interchangeable in-game: which physical slot a
# trinket sits in doesn't matter, only that the raider has both of the best two equipped somewhere
#: but Droptimizer sims each named slot independently, and its two rankings for a pair can
# disagree (confirmed real: a spec-reference sim ranked "Emberwing Feather" as trinket2's top pick
# and a completely different item as trinket1's top pick, with Emberwing Feather nowhere in
# trinket1's own top 3). Checking a slot's current item only against that same named slot's
# candidates would wrongly flag a genuinely correct trinket/ring as missing just because the sim
# happened to rank it under the other slot: see the bis_item_ids union below.
_SLOT_PAIRS = {
    "finger1": "finger2",
    "finger2": "finger1",
    "trinket1": "trinket2",
    "trinket2": "trinket1",
}

# Standard in-game equipment order, for the BIS tab's per-raider slot table: matches
# DroptimizerSim.results[].slot's slugs (see bot/raidbots_client.py).
SLOT_ORDER = [
    "head",
    "neck",
    "shoulder",
    "back",
    "chest",
    "wrist",
    "hands",
    "waist",
    "legs",
    "feet",
    "finger1",
    "finger2",
    "trinket1",
    "trinket2",
    "main_hand",
    "off_hand",
]

# Same shape as SLOT_ORDER above, one card per physical slot (finger1/finger2, trinket1/trinket2
# shown separately, like DPS): QE Live itself only ever gives one shared "finger"/"trinket"
# candidate pool per raider (see bot/qe_automation.py:_QE_SLOT_SLUGS, QE doesn't distinguish which
# physical ring/trinket slot a candidate would replace), so both cards rank the *same* candidates
# (via _HEALER_QE_SLOT below): they only differ in which of the raider's two actually-equipped
# items is merged in as that card's own "currently equipped" entry (see _healer_bis_context),
# same idea as DPS's own two independently-ranked (and sometimes disagreeing) finger1/finger2
# columns, just derived from one shared list instead of two independently-simmed ones.
HEALER_SLOT_ORDER = SLOT_ORDER

# HEALER_SLOT_ORDER display slot -> the QE Live slot its candidate pool is scraped under.
_HEALER_QE_SLOT = {
    "finger1": "finger",
    "finger2": "finger",
    "trinket1": "trinket",
    "trinket2": "trinket",
}

# How many of a slot's upgrade candidates (already filtered to perc_diff > 0: QE Live never
# reports a negative/non-upgrade delta, see QeUpgradeFinderSim's docstring) to show before
# collapsing the rest: generous relative to BIS's DPS top-3, since a healer slot rarely has more
# than one or two genuine upgrades at once.
HEALER_BIS_TOP_N = 5


def _roster_stats(raiders: list[Raider]) -> dict:
    composition: Counter = Counter()
    armor: Counter = Counter()
    tokens: Counter = Counter()

    for r in raiders:
        composition[r.role] += 1
        armor_type = ARMOR_TYPE.get(r.wow_class, "Unknown")
        armor[armor_type] += 1
        token = TIER_TOKEN.get(r.wow_class, "Unknown")
        tokens[token] += 1

    return {
        "composition": {
            "Tank": composition["tank"],
            "Healer": composition["healer"],
            "Ranged": composition["ranged"],
            "Melee": composition["melee"],
            "Total": sum(composition.values()),
        },
        "armor": {k: armor[k] for k in ("Cloth", "Leather", "Mail", "Plate")},
        "tokens": {k: tokens[k] for k in ("Dreadful", "Mystic", "Venerated", "Zenith")},
    }


def _selection_grid(raid: WowAuditRaid) -> dict:
    """Builds a boss-by-character selection table from encounters[].selections (wowaudit's raw
    per-boss lineup data: the same data its own "selections_image" is rendered from). Rows are
    every character referenced by at least one enabled encounter, sorted tank/healer/melee/ranged
    then by name within each group.
    """
    # Keyed by the top-level signup, not signup["character"]: character.role is the character's
    # default/roster-configured role in wowaudit, while signup.role is their role for this
    # specific raid (e.g. flexing an offspec), which is what the lineup table should show.
    signup_by_character_id = {s["character"]["id"]: s for s in raid.signups}
    encounters = [e for e in raid.encounters if e.get("enabled")]

    row_order: list[int] = []
    seen: set[int] = set()
    per_encounter_selected: list[dict[int, bool]] = []
    for encounter in encounters:
        selected = {
            sel["character_id"]: sel["selected"]
            for sel in encounter.get("selections", [])
        }
        per_encounter_selected.append(selected)
        for character_id in selected:
            if character_id not in seen:
                seen.add(character_id)
                row_order.append(character_id)

    rows = []
    for character_id in row_order:
        signup = signup_by_character_id.get(character_id, {})
        character = signup.get("character", {"name": "Unknown"})
        role = signup.get("role", "")
        rows.append(
            {
                "character": character,
                "role": role,
                "selected": [
                    selected.get(character_id, False)
                    for selected in per_encounter_selected
                ],
            }
        )
    rows.sort(
        key=lambda row: (
            ROLE_ORDER.get(row["role"], len(ROLE_ORDER)),
            row["character"]["name"],
        )
    )
    return {"encounters": encounters, "rows": rows}


async def _setup_boss_order(session: AsyncSession, instance: str) -> dict[str, int]:
    """Maps lowercase boss name -> Boss.order for the raid tier matching wowaudit's instance
    name: the fallback ordering used when a raid has no officer-set boss_order override (see
    WowAuditRaid.boss_order), rather than whatever order wowaudit's API happens to return
    encounters in.
    """
    tier = await session.scalar(
        select(Tier).options(selectinload(Tier.bosses)).where(Tier.name.ilike(instance))
    )
    if tier is None:
        return {}
    return {boss.name.lower(): boss.order for boss in tier.bosses}


def _encounter_rosters(raid: WowAuditRaid, setup_order: dict[str, int]) -> list[dict]:
    """For each enabled encounter, splits its selections into the in-game-style raid frame
    (selected, sorted tank/healer/melee/ranged then name, padded to a fixed 4x5 grid) and the
    bench (everyone else with a selection entry for that encounter, i.e. signed up but not
    picked for this specific boss). Encounters are ordered by raid.boss_order if an officer has
    set one for this specific raid night, else by setup_order (Boss.order from /settings/).
    """
    signup_by_character_id = {s["character"]["id"]: s for s in raid.signups}

    def _character_role(character_id: int) -> tuple[dict, str]:
        signup = signup_by_character_id.get(character_id, {})
        return signup.get("character", {"name": "Unknown"}), signup.get("role", "")

    encounters = [e for e in raid.encounters if e.get("enabled")]
    if raid.boss_order:
        order = {name: i for i, name in enumerate(raid.boss_order)}
    else:
        order = setup_order
    encounters.sort(key=lambda e: order.get(e["name"].lower(), len(order)))

    rosters = []
    for encounter in encounters:
        selected_ids = []
        benched_ids = []
        for sel in encounter.get("selections", []):
            (selected_ids if sel["selected"] else benched_ids).append(
                sel["character_id"]
            )

        def _sort_key(character_id: int) -> tuple[int, str]:
            character, role = _character_role(character_id)
            return (ROLE_ORDER.get(role, len(ROLE_ORDER)), character["name"])

        selected_ids.sort(key=_sort_key)
        benched_ids.sort(key=_sort_key)

        slots = []
        for cid in selected_ids:
            character, role = _character_role(cid)
            slots.append({**character, "role": role})
        slots += [None] * (RAID_FRAME_SIZE - len(slots))
        rosters.append(
            {
                "name": encounter["name"],
                "slots": slots,
                "benched": [_character_role(cid)[0] for cid in benched_ids],
            }
        )
    return rosters


def _swap_list(rosters: list[dict]) -> list[dict]:
    """Who swaps in/out of the selected 20 between each consecutive boss, in the same order the
    rosters are displayed in.
    """
    transitions = []
    for previous, current in pairwise(rosters):
        previous_ids = {c["id"]: c for c in previous["slots"] if c}
        current_ids = {c["id"]: c for c in current["slots"] if c}
        swapped_out = sorted(
            (c for cid, c in previous_ids.items() if cid not in current_ids),
            key=lambda c: c["name"],
        )
        swapped_in = sorted(
            (c for cid, c in current_ids.items() if cid not in previous_ids),
            key=lambda c: c["name"],
        )
        if swapped_out or swapped_in:
            transitions.append(
                {
                    "from": previous["name"],
                    "to": current["name"],
                    "out": swapped_out,
                    "in": swapped_in,
                }
            )
    return transitions


def _rank_candidates(sims: list[DroptimizerSim]) -> dict[str, list[dict]]:
    """Returns {slot: [candidates sorted by dps desc]}, deduped by item_id per slot (keeping the
    higher-dps entry if the same item appears more than once for a slot).

    An identity (raider or spec reference) commonly has more than one active sim at once (raid +
    M+ + crafted, or two different M+ tracks): each sim's `is_current` "keep this slot as-is"
    entries (see bot/raidbots_client.py) are anchored to *that sim's own* baseline_dps, which
    drifts by a few hundred dps between independent report runs even for identical gear (RNG/fight
    style differences), confirmed real. Blending is_current entries from more than one sim into
    one ranking would compare those mismatched scales directly, letting a stale sim's "current
    gear" entry outrank a genuine upgrade purely from that drift: so only the most-recently-simmed
    sim's is_current entries are kept; every sim still contributes its real swap-candidate
    (non-current) results.

    Whether an is_current entry is correctly flagged `tier` depends on that report's own
    itemLibrary happening to include the equipped item: confirmed real that a narrow report
    (e.g. one of the individually-simmed Mythic+ dungeons) doesn't embed data for a raid tier
    piece the raider has equipped from an unrelated source, so bot/raidbots_client.py can't
    resolve it and reports tier=False even though the item genuinely is tier. Since a real item's
    tier status is a fixed fact (not something that legitimately differs report to report, unlike
    baseline_dps), it's patched back in from *any* of the raider's sims that did resolve it,
    rather than only trusting whichever sim happened to be simmed most recently.
    """
    latest_sim = max(sims, key=lambda s: s.simmed_at) if sims else None
    tier_by_item_id = {
        result["item_id"]
        for sim in sims
        for result in sim.results
        if result.get("is_current") and result.get("tier")
    }
    by_slot: dict[str, dict[int, dict]] = {}
    for sim in sims:
        for result in sim.results:
            if result.get("is_current") and sim is not latest_sim:
                continue
            if result.get("is_current") and result["item_id"] in tier_by_item_id:
                result = {**result, "tier": True}
            slot_items = by_slot.setdefault(result["slot"], {})
            item_id = result["item_id"]
            if item_id not in slot_items or result["dps"] > slot_items[item_id]["dps"]:
                slot_items[item_id] = result
    return {
        slot: sorted(items.values(), key=lambda r: r["dps"], reverse=True)
        for slot, items in by_slot.items()
    }


def _annotate_upgrade(item: dict, baseline_dps: float) -> dict:
    """Adds is_upgrade/dps_gain/dps_gain_pct to a candidate, comparing it against the identity's
    (raider's or reference sim's) own baseline_dps: the "keep everything as currently equipped"
    number every Droptimizer report computes for itself. A candidate never beats a strictly higher
    baseline just by being the top-ranked option among the tested alternatives (see own_baseline_dps
    below), so this same check applies to spec-reference candidates too, not just a raider's own.
    """
    dps_gain = item["dps"] - baseline_dps
    return {
        **item,
        "is_upgrade": dps_gain > 0,
        "dps_gain": dps_gain,
        "dps_gain_pct": (dps_gain / baseline_dps) * 100,
    }


def _top_bis(sims: list[DroptimizerSim], n: int | None = 3) -> dict[str, list[dict]]:
    """Top-`n` distinct candidates per slot (deduped by item_id, keeping the higher-dps entry if
    the same item appears more than once for a slot), each annotated with `delta`/`delta_pct`
    (dps/pct behind that slot's own top pick): every slot's list is independently informative,
    so this doesn't attempt any cross-slot resolution (e.g. the same ring/trinket legitimately
    topping both of its paired slots, or a two-handed weapon pick sitting next to off-hand
    options); an officer browsing the list can already see both and judge which loadout to go for.
    `n=None` returns every candidate (still with delta/delta_pct) rather than just the top few --
    used by the boss-loot view to look up the dps of whatever's currently equipped even when it
    doesn't rank near the top (see _raider_slot_bis_entries).

    Callers needing an upgrade-over-baseline check (see own_baseline_dps in _bis_context) apply
    _annotate_upgrade to this function's output themselves: not baked in here, since the
    reference sim's own baseline_dps is a different value from a raider's own sim.
    """
    ranked = _rank_candidates(sims)
    top: dict[str, list[dict]] = {}
    for slot, candidates in ranked.items():
        best_dps = candidates[0]["dps"]
        entries = [
            {
                **candidate,
                "delta": best_dps - candidate["dps"],
                "delta_pct": (best_dps - candidate["dps"]) / best_dps * 100,
            }
            for candidate in candidates
        ]
        top[slot] = entries if n is None else entries[:n]
    return top


def _bis_item_ids_for_slot(slot: str, own_top: dict[str, list[dict]]) -> set[int]:
    """Item ids counted as BIS for `slot`: itself plus its paired slot (see _SLOT_PAIRS) --
    from own-sim candidates within BIS_MATCH_THRESHOLD_PCT of that slot's own top pick. Shared by
    _bis_context (per-raider BIS tab) and _raider_bis_drops (boss-loot tab's per-item raider
    counts) so both views' notion of "BIS" never drifts apart.
    """
    match_candidates = own_top.get(slot, [])
    if slot in _SLOT_PAIRS:
        match_candidates += own_top.get(_SLOT_PAIRS[slot], [])
    return {
        opt["item_id"]
        for opt in match_candidates
        if opt["delta_pct"] <= BIS_MATCH_THRESHOLD_PCT
    }


async def _bis_context(session: AsyncSession, raiders: list[Raider]) -> dict[str, Any]:
    """Best-in-slot comparison data for /raid/'s BIS tab, one raider at a time (like /logs/'s
    Player tab) rather than one big everyone-at-once table: what an officer actually wants is
    "how does this specific raider compare," not a wall of every raider in a spec.

    Not scoped to any raid `Tier`: a single Droptimizer report already spans every raid
    instance released so far in the current season at once (see DroptimizerSim's docstring), so
    there's no single tier one sim could correctly be filed under. A newer sim of the same source
    just replaces the previous one for that identity, so whatever's stored is already "current."
    """
    sims = list(await session.scalars(select(DroptimizerSim)))

    raider_sims_by_id: dict[int, list[DroptimizerSim]] = {}
    for sim in sims:
        raider_sims_by_id.setdefault(sim.raider_id, []).append(sim)

    def _sim_summary(sim: DroptimizerSim) -> dict:
        return {
            "source": sim.source,
            "track": sim.track,
            "dungeon": sim.dungeon,
            "simmed_at": sim.simmed_at,
            "imported_at": sim.imported_at,
            "report_id": sim.report_id,
        }

    # Fetched for every raider being shown, not just ones with an ingested sim: the BIS tab
    # still shows a raider's actual current gear (from the 2-hourly Blizzard sync) even before
    # any Droptimizer report has been pasted for them.
    current_gear_rows = list(
        await session.scalars(
            select(RaiderCurrentGear).where(
                RaiderCurrentGear.raider_id.in_([r.id for r in raiders])
            )
        )
        if raiders
        else []
    )
    current_by_raider: dict[int, dict[str, RaiderCurrentGear]] = {}
    for row in current_gear_rows:
        current_by_raider.setdefault(row.raider_id, {})[row.slot] = row

    raider_bis = []
    for raider in raiders:
        raider_sims = raider_sims_by_id.get(raider.id, [])
        has_sim = bool(raider_sims)
        # Without an own sim there's no way to know this raider's actual spec (Raider only
        # tracks wow_class/role, not spec). own_top/own_baseline_dps all stay empty/None
        # below, which naturally makes every slot fall back to "current gear only, no BIS
        # comparison available."
        wow_class = raider_sims[0].wow_class if has_sim else raider.wow_class
        spec = raider_sims[0].spec if has_sim else None
        # Ranked once with nothing truncated so a slot where the equipped item ranks below the
        # top 3 can still show every item between the top pick and the equipped one (see
        # own_extra_options below): own_top is just this list's first 3 per slot, so the two
        # views (top-3 always shown, everything else collapsed) never disagree on ranking.
        own_full = _top_bis(raider_sims, n=None) if has_sim else {}
        own_top = {slot: options[:3] for slot, options in own_full.items()}
        latest_own_sim = (
            max(raider_sims, key=lambda s: s.simmed_at) if has_sim else None
        )
        current_gear = current_by_raider.get(raider.id, {})
        current_gear_updated_at = max(
            (row.updated_at for row in current_gear.values()), default=None
        )
        own_sim_summaries = sorted(
            (_sim_summary(sim) for sim in raider_sims),
            key=lambda s: (s["source"], s["track"], s["dungeon"] or ""),
        )

        # Confirmed against a real report: Raidbots' own "Current Gear" row sits *inside* the
        # ranked candidate list at its baseline dps, and several candidates in a given slot can
        # score below it (a slot with no real upgrade available at all): so picking the
        # highest-dps candidate per slot without checking it against the raider's own baseline
        # risks presenting a downgrade as if it were a recommendation. Uses the most recently
        # simmed of the raider's own sims as the baseline, since all of them are snapshots of
        # roughly the same currently-equipped gear.
        own_baseline_dps = latest_own_sim.baseline_dps if latest_own_sim else None

        # The off-hand options are only relevant if that slot's top main-hand pick is actually
        # one-handed: otherwise they'd sit right next to a two-handed weapon and read as
        # "recommends both a staff and an off-hand."
        own_main_hand_options = own_top.get("main_hand", [])
        own_uses_two_hander = bool(
            own_main_hand_options and own_main_hand_options[0]["two_handed"]
        )

        rows = []
        for slot in SLOT_ORDER:
            own_options = [
                {**_annotate_upgrade(item, own_baseline_dps), "rank": rank}
                for rank, item in enumerate(own_top.get(slot, []), start=1)
            ]
            current = current_gear.get(slot)

            # If the equipped item ranks below the top 3 shown above, extend the list down to
            # (and including) wherever it actually sits: collapsed behind a toggle in the
            # template: so a raider who's badly behind on a slot can see exactly how many
            # upgrades exist rather than just "worse than these 3."
            own_extra_options = []
            if current is not None:
                full_slot_options = own_full.get(slot, [])
                current_rank = next(
                    (
                        i
                        for i, item in enumerate(full_slot_options, start=1)
                        if item["item_id"] == current.item_id
                    ),
                    None,
                )
                if current_rank is not None and current_rank > len(own_options):
                    own_extra_options = [
                        {**_annotate_upgrade(item, own_baseline_dps), "rank": rank}
                        for rank, item in enumerate(full_slot_options, start=1)
                        if len(own_options) < rank <= current_rank
                    ]
            # A slot's top-3 list can span a wide dps range (a tier slot's #2/#3 pick can trail
            # the #1 pick by several percent purely from the 4-set bonus breaking, confirmed
            # real): being merely "in the top 3" doesn't make an item a viable substitute for
            # the actual top pick. Only the top pick itself, plus anything within
            # BIS_MATCH_THRESHOLD_PCT of it (delta_pct, already computed relative to that slot's
            # own top pick by _top_bis), counts as an acceptable match: e.g. a +0.02% pick and
            # the current item it barely edges out are both genuinely fine. finger/trinket pairs
            # pull candidates from both paired slots (see _SLOT_PAIRS) since which physical slot
            # a ring/trinket sits in doesn't matter in-game, only whether it's equipped somewhere.
            bis_item_ids = _bis_item_ids_for_slot(slot, own_top)
            has_candidates = bool(own_options) or (
                slot in _SLOT_PAIRS and bool(own_top.get(_SLOT_PAIRS[slot]))
            )

            if current and has_candidates:
                current_status = (
                    "match" if current.item_id in bis_item_ids else "missing"
                )
            else:
                # No own sim to compare against yet: current gear is shown, but there's
                # nothing to judge it against yet (see has_sim above).
                current_status = None

            # The is_current entry in the latest own sim's own results (see _rank_candidates)
            # records what was actually equipped in that slot at simming time. If today's live
            # (2-hourly-synced) item differs, the raider has gotten a real gear change since
            # their last sim, so own_baseline_dps and every dps/rank number in own_options below
            # are stale for this slot: a new upgrade might already be equipped without the sim
            # knowing, or the sim's "top pick" might already have been replaced by something
            # worse. Only meaningful once a sim exists at all.
            sim_time_item_id = next(
                (
                    item["item_id"]
                    for item in own_full.get(slot, [])
                    if item.get("is_current")
                ),
                None,
            )
            gear_changed_since_sim = bool(
                current
                and sim_time_item_id is not None
                and current.item_id != sim_time_item_id
            )

            rows.append(
                {
                    "slot": slot,
                    "current": current,
                    "current_status": current_status,
                    "own_options": own_options,
                    "own_extra_options": own_extra_options,
                    "own_baseline_dps": own_baseline_dps,
                    "own_offhand_caveat": slot == "off_hand" and own_uses_two_hander,
                    "gear_changed_since_sim": gear_changed_since_sim,
                }
            )

        # Droptimizer only ever tests one slot swap at a time against the currently-equipped
        # baseline, so independently picking the highest-dps item per tier slot doesn't
        # guarantee the resulting set of picks still hits the class's 4-set bonus: flagged
        # here rather than silently trusted, since the per-item dps numbers alone don't capture
        # that tradeoff.
        own_tier_count = sum(
            1 for slot in TIER_SLOTS if (own_top.get(slot) or [{}])[0].get("tier")
        )

        gear_changed_slot_count = sum(
            1 for row in rows if row["gear_changed_since_sim"]
        )

        raider_bis.append(
            {
                "raider": raider,
                "has_sim": has_sim,
                "wow_class": wow_class,
                "spec": spec,
                "own_tier_count": own_tier_count,
                "gear_changed_slot_count": gear_changed_slot_count,
                "current_gear_updated_at": current_gear_updated_at,
                "own_sim_summaries": own_sim_summaries,
                "rows": rows,
            }
        )

    return {
        "raider_bis": raider_bis,
        "bis_match_threshold_pct": BIS_MATCH_THRESHOLD_PCT,
    }


async def _healer_bis_context(
    session: AsyncSession, raiders: list[Raider]
) -> dict[str, Any]:
    """Best-in-slot comparison data for /raid/'s BIS tab's Healers section, the QE Live Upgrade
    Finder equivalent of _bis_context above: a parallel view rather than merged into
    raider_bis, since QeUpgradeFinderSim's data shape is meaningfully different from
    DroptimizerSim's: percent-only (no dps/baseline to compute an is_upgrade delta from: QE
    Live already floors every non-upgrade candidate to 0%, see QeUpgradeFinderSim's docstring),
    and no downgrade detection.

    Scoped to raiders with `role == "healer"`: the same population the QE Live automation
    itself targets (bot/qe_automation.py:HEALER_SPEC_TILES, scripts/run_qe_upgrade_finder.py's
    Sim Spec check): rather than "has a QeUpgradeFinderSim row", so a healer who hasn't been
    run yet still gets a card (mirrors _bis_context showing every raider regardless of has_sim).
    """
    healer_raiders = [r for r in raiders if r.role == "healer"]
    if not healer_raiders:
        return {"healer_bis": []}

    healer_ids = [r.id for r in healer_raiders]
    sims = list(
        await session.scalars(
            select(QeUpgradeFinderSim).where(
                QeUpgradeFinderSim.raider_id.in_(healer_ids)
            )
        )
    )
    sim_by_raider_id = {sim.raider_id: sim for sim in sims}

    current_gear_rows = list(
        await session.scalars(
            select(RaiderCurrentGear).where(RaiderCurrentGear.raider_id.in_(healer_ids))
        )
    )
    current_by_raider: dict[int, dict[str, RaiderCurrentGear]] = {}
    for row in current_gear_rows:
        current_by_raider.setdefault(row.raider_id, {})[row.slot] = row

    # What was actually equipped the last time this raider's QE Live run successfully ingested
    # (see QeGearSnapshot, written by scripts/run_qe_upgrade_finder.py:_record_gear_snapshot) --
    # QE Live's own candidate list has no synthetic "current gear" entry to compare against the
    # way DroptimizerSim's is_current entries let the DPS side do (see _rank_candidates's
    # gear_changed_since_sim), so this snapshot is the only record of what the sim actually ran
    # against.
    gear_snapshots = list(
        await session.scalars(
            select(QeGearSnapshot).where(QeGearSnapshot.raider_id.in_(healer_ids))
        )
    )
    snapshot_item_id_by_raider: dict[int, dict[str, int]] = {}
    for snapshot in gear_snapshots:
        snapshot_item_id_by_raider[snapshot.raider_id] = {
            entry["slot"]: entry["item_id"] for entry in snapshot.gear_signature
        }

    healer_bis = []
    for raider in healer_raiders:
        sim = sim_by_raider_id.get(raider.id)
        current_gear = current_by_raider.get(raider.id, {})
        snapshot_item_ids = snapshot_item_id_by_raider.get(raider.id, {})

        rows = []
        for slot in HEALER_SLOT_ORDER:
            qe_slot = _HEALER_QE_SLOT.get(slot, slot)
            candidates = sorted(
                (
                    item
                    for item in (sim.results if sim else [])
                    if item["slot"] == qe_slot
                ),
                key=lambda item: item["perc_diff"],
                reverse=True,
            )
            # QE Live's own perc_diff is already "% HPS gained by swapping to this candidate
            # instead of what's currently equipped" (unlike Droptimizer's dps, which needs a
            # separate baseline_dps subtraction): so, unlike _bis_context's own_baseline_dps
            # dance, the best genuine candidate's perc_diff directly answers "how far behind is
            # current gear," with no indirection needed.
            genuine_raw = [
                c for c in candidates if c["perc_diff"] > NEGLIGIBLE_UPGRADE_PCT
            ]
            current = current_gear.get(slot)
            best_gain = genuine_raw[0]["perc_diff"] if genuine_raw else 0.0

            # A candidate only counts as this slot's real BIS pick if it's within
            # BIS_MATCH_THRESHOLD_PCT of the best genuine gain: same idiom as the DPS side's
            # _bis_item_ids_for_slot, so e.g. a slot's #2/#3 pick trailing the top by several
            # percent doesn't get treated as an equally-good alternative just for being a
            # "genuine" (perc_diff > 0) upgrade. Tagged per-item (not filtered out of `upgrades`
            # entirely) since the BIS tab's own ranked list still wants to show every real
            # candidate for context: only _healer_bis_drops (Boss Loot) uses this to decide
            # which items are worth surfacing as "who needs this." Copies each candidate rather
            # than mutating it in place: `candidates` holds the same dict objects `sim.results`
            # does, shared across finger1/finger2's independent passes over this slot.
            genuine = [
                {
                    **c,
                    "is_bis": (best_gain - c["perc_diff"]) <= BIS_MATCH_THRESHOLD_PCT,
                }
                for c in genuine_raw
            ]

            # Same BIS_MATCH_THRESHOLD_PCT idiom as the DPS side: a candidate beating current
            # gear by less than the threshold isn't a real enough gain to call current gear
            # "missing": only flip to missing once the best genuine candidate clears it. `None`
            # (not shown) rather than a default "match" when there's no sim at all, since there's
            # nothing to judge current gear against yet (mirrors _bis_context's has_sim gating).
            current_status = None
            if sim is not None and current is not None:
                current_status = (
                    "match" if best_gain <= BIS_MATCH_THRESHOLD_PCT else "missing"
                )

            # Only meaningful once both a snapshot and today's live gear exist for this slot --
            # `snapshot_item_ids` is empty for a raider never successfully run yet, and a slot QE
            # Live doesn't cover (there is none, but mirrors the DPS side's own guard) would have
            # no entry either. See QeGearSnapshot's docstring: recorded only after a successful
            # ingest, so an in-flight/failed run never marks a stale snapshot as current.
            gear_changed_since_sim = (
                sim is not None
                and current is not None
                and slot in snapshot_item_ids
                and snapshot_item_ids[slot] != current.item_id
            )

            # Mirrors DroptimizerSim's synthetic is_current entry (see its docstring) so the
            # ranked list reads the same way DPS's does: "Currently equipped" at its own rank
            # rather than only shown separately above. Unlike Droptimizer, QE Live's own
            # candidate list never includes what's already worn (its percent is defined relative
            # to swapping away from current gear, so the current item's own value is trivially
            # 0.0): synthesized here instead. finger1/finger2 (and trinket1/trinket2) share the
            # same `genuine` candidate pool (via qe_slot above) but each merges in only its own
            # physical slot's current item, so the two cards end up independently ranked even
            # though QE itself never distinguished them: same idea as DPS's own two
            # independently-simmed finger1/finger2 rankings. Only added once a sim exists, since
            # there's nothing to rank a current item's position against otherwise.
            ranked = list(genuine)
            if sim is not None and current is not None:
                ranked.append(
                    {
                        "item_id": current.item_id,
                        "name": current.name,
                        "icon": None,
                        "item_level": current.item_level,
                        "perc_diff": 0.0,
                        "slot": slot,
                        "source": None,
                        "tier": current.tier,
                        "is_current": True,
                    }
                )
            ranked.sort(key=lambda item: item["perc_diff"], reverse=True)
            upgrades = [
                {**c, "rank": rank}
                for rank, c in enumerate(ranked[:HEALER_BIS_TOP_N], start=1)
            ]

            rows.append(
                {
                    "slot": slot,
                    "current": current,
                    "current_status": current_status,
                    "gear_changed_since_sim": gear_changed_since_sim,
                    "upgrades": upgrades,
                }
            )

        gear_changed_slot_count = sum(
            1 for row in rows if row["gear_changed_since_sim"]
        )

        healer_bis.append(
            {
                "raider": raider,
                "has_sim": sim is not None,
                "spec": sim.spec if sim else raider.sim_spec,
                "simmed_at": sim.simmed_at if sim else None,
                "gear_changed_slot_count": gear_changed_slot_count,
                "rows": rows,
            }
        )

    return {"healer_bis": healer_bis}


def _source_label_parts(source_label: str) -> tuple[str, str | None] | None:
    """Splits a DroptimizerSim result's source_label (built by
    bot/raidbots_client.py:_resolve_source_label) into (instance_name, boss_name): boss_name is
    None for a general/unattributed source ("<Instance> (general)"). Returns None for
    "Unknown source"/"Currently equipped", which have no instance to attribute at all.
    """
    if " / " in source_label:
        instance, boss = source_label.split(" / ", 1)
        return instance, boss
    if source_label.endswith(" (general)"):
        return source_label[: -len(" (general)")], None
    return None


def _raider_slot_bis_entries(
    raider: Raider,
    slot: str,
    own_top: dict[str, list[dict]],
    full_ranked: dict[str, list[dict]],
    current_gear: dict[str, RaiderCurrentGear],
) -> list[tuple[int, dict]]:
    """For one raider/slot, returns [(item_id, item_metadata_and_raider_entry), ...] for every
    candidate within BIS_MATCH_THRESHOLD_PCT of that slot's top pick (own sim only: no
    spec-reference fallback, since the boss-loot view only counts raiders who've actually been
    simmed). `own_top` is the raider's top-3-per-slot ranking, used to decide which candidates
    clear the BIS threshold at all; `full_ranked` is the same ranking with nothing truncated (see
    _top_bis(n=None)), used both to look up the dps of whatever's actually equipped even when it
    doesn't rank near the top of the slot, and to build each candidate's `alternatives` list all
    the way down to (and one past) wherever the equipped item sits, rather than a fixed top-2/3.

    `own_top`/`full_ranked` are built from Droptimizer's own tested candidate list, which isn't
    restricted to raid drops: a raider's equipped item can legitimately be from Mythic+ or
    crafted and still out-dps every raid item in that slot (e.g. a BIS M+ trinket). A candidate is
    only surfaced as something the raider still needs (`is_covered=False`) if their current gear's
    dps is strictly less than that candidate's: an exact item_id match is just the special case
    where dps is trivially equal.

    Rings and trinkets can be worn in either of their two named slots interchangeably in-game, but
    Droptimizer tests each named slot (finger1/finger2, trinket1/trinket2) independently, so
    coverage checks a candidate against *both* paired slots' current items, not just the one
    matching the candidate's own named slot: otherwise a raider whose better ring happens to sit
    in finger1 would wrongly show as still needing a finger2 candidate their finger1 ring already
    covers. `_bis_item_ids_for_slot` already applies the same paired-slot merge to decide what
    counts as BIS at all; this mirrors it for the per-raider coverage check.
    """
    candidates = own_top.get(slot, [])
    bis_ids = _bis_item_ids_for_slot(slot, own_top)
    current = current_gear.get(slot)
    paired_slot = _SLOT_PAIRS.get(slot)
    paired_current = current_gear.get(paired_slot) if paired_slot else None

    def _dps_lookup(
        gear: RaiderCurrentGear | None, search_slot: str | None
    ) -> dict | None:
        if gear is None or search_slot is None:
            return None
        return next(
            (
                c
                for c in full_ranked.get(search_slot, [])
                if c["item_id"] == gear.item_id
            ),
            None,
        )

    # The item actually equipped in this slot when the sim ran always has a real dps entry in its
    # own slot's results (Droptimizer synthesizes an is_current entry per equipped slot: see
    # DroptimizerSim's docstring). So this is only None if the raider's live (2-hourly-synced)
    # gear.item_id has since diverged from that: a real gear change since their last sim, same
    # condition _bis_context calls gear_changed_since_sim: not "no sim at all" (the caller
    # already guarantees a sim exists here, see _raider_bis_drops).
    current_match = _dps_lookup(current, slot)
    current_display = (
        {
            "item_id": current.item_id,
            "name": current.name,
            "item_level": current.item_level,
            "tier": current.tier,
            "icon": current_match.get("icon") if current_match else None,
            "delta": current_match["delta"] if current_match else None,
            "delta_pct": current_match["delta_pct"] if current_match else None,
            "gear_changed_since_sim": current_match is None,
        }
        if current
        else None
    )

    coverage_dps_entries = [
        entry
        for entry in (
            current_match,
            _dps_lookup(current, paired_slot),
            _dps_lookup(paired_current, slot),
            _dps_lookup(paired_current, paired_slot),
        )
        if entry is not None
    ]
    best_coverage_dps = (
        max(entry["dps"] for entry in coverage_dps_entries)
        if coverage_dps_entries
        else None
    )
    covering_item_ids = {
        gear.item_id for gear in (current, paired_current) if gear is not None
    }
    full_slot_candidates = full_ranked.get(slot, [])

    def _alternatives_through_equipped(candidate_item_id: int) -> list[dict]:
        """Every candidate ranked between the displayed item and the raider's own equipped item
        (inclusive), plus one row past it: so an officer can see exactly how far behind their
        real gear is, rather than a fixed top-2 slice that could stop short of (or overshoot)
        where it actually sits. Falls back to a fixed top-2 slice if the equipped item isn't
        found in this slot's candidate list at all (only possible if current_match is None,
        i.e. the raider has no sim for this slot).
        """
        if current_match is None:
            return [
                c for c in full_slot_candidates[:3] if c["item_id"] != candidate_item_id
            ][:2]
        equipped_idx = next(
            (
                i
                for i, c in enumerate(full_slot_candidates)
                if c["item_id"] == current_match["item_id"]
            ),
            None,
        )
        if equipped_idx is None:
            return [
                c for c in full_slot_candidates[:3] if c["item_id"] != candidate_item_id
            ][:2]
        window_end = min(equipped_idx + 1, len(full_slot_candidates) - 1)
        return [
            c
            for c in full_slot_candidates[: window_end + 1]
            if c["item_id"] != candidate_item_id
        ]

    entries = []
    for candidate in candidates:
        if candidate["item_id"] not in bis_ids:
            continue
        is_exact_match = candidate["item_id"] in covering_item_ids
        is_covered = is_exact_match or (
            best_coverage_dps is not None
            and best_coverage_dps
            >= candidate["dps"] * (1 - NEGLIGIBLE_UPGRADE_PCT / 100)
        )
        alternatives = _alternatives_through_equipped(candidate["item_id"])
        # How much of a real dps upgrade this specific candidate is over the raider's own
        # currently-equipped item in this slot: distinct from candidate["delta_pct"], which is
        # relative to the slot's #1 pick, not to what the raider actually has on. Used to sort
        # the Boss Loot tab by "biggest upgrade" rather than raw raider count. None when there's
        # no current-gear dps to compare against (no sim data for whatever's equipped).
        upgrade_pct = (
            (candidate["dps"] - current_match["dps"]) / current_match["dps"] * 100
            if current_match is not None and current_match["dps"] > 0
            else None
        )
        entries.append(
            (
                candidate["item_id"],
                {
                    "item": candidate,
                    "raider_entry": {
                        "raider": raider,
                        "slot": slot,
                        "kind": "dps",
                        "is_covered": is_covered,
                        "is_exact_match": is_exact_match,
                        "current": current_display,
                        "alternatives": alternatives,
                        "upgrade_pct": upgrade_pct,
                    },
                },
            )
        )
    return entries


def _raider_bis_drops(
    raiders: list[Raider],
    raider_sims_by_id: dict[int, list[DroptimizerSim]],
    current_by_raider: dict[int, dict[str, RaiderCurrentGear]],
) -> dict[int, dict]:
    """Item id -> {item metadata, raiders: [...], equipped_raiders: [...]} for every (raider,
    slot) whose own Mythic raid sim puts an item within BIS_MATCH_THRESHOLD_PCT of that slot's
    top pick: the reverse of _bis_context's per-raider view, used by /raid/'s Boss Loot tab to
    answer "who is this item BIS for." `raiders` only lists raiders still missing the item;
    raiders whose current gear already covers it (see `is_covered` in _raider_slot_bis_entries --
    either the exact item, or a different, equal-or-better item from another source such as
    Mythic+) are counted separately in `equipped_raiders` so the item itself still shows up
    (rather than disappearing) even when everyone who'd want it already has something as good.
    """
    items_by_id: dict[int, dict] = {}
    seen_raider_items: set[tuple[int, int]] = set()
    for raider in raiders:
        raider_sims = raider_sims_by_id.get(raider.id, [])
        if not raider_sims:
            continue
        own_top = _top_bis(raider_sims)
        full_ranked = _top_bis(raider_sims, n=None)
        current_gear = current_by_raider.get(raider.id, {})
        for slot in own_top:
            for item_id, entry in _raider_slot_bis_entries(
                raider, slot, own_top, full_ranked, current_gear
            ):
                # A slot-paired item (finger1/finger2, trinket1/trinket2) can independently clear
                # the threshold under both named slots: dedup so the same raider doesn't get
                # listed twice under the same item.
                key = (raider.id, item_id)
                if key in seen_raider_items:
                    continue
                seen_raider_items.add(key)
                item = entry["item"]
                bucket = items_by_id.setdefault(
                    item_id,
                    {
                        "item_id": item_id,
                        "name": item["name"],
                        "icon": item.get("icon"),
                        "item_level": item.get("item_level"),
                        "slot": item["slot"],
                        "source_label": item["source_label"],
                        "two_handed": item.get("two_handed", False),
                        "tier": item.get("tier", False),
                        "raiders": [],
                        "equipped_raiders": [],
                    },
                )
                if entry["raider_entry"]["is_covered"]:
                    bucket["equipped_raiders"].append(entry["raider_entry"])
                    continue
                bucket["raiders"].append(entry["raider_entry"])
    return items_by_id


def _item_max_upgrade_pct(item: dict) -> float:
    """Highest upgrade_pct among an item's raiders: how big an upgrade this item is for
    whichever raider it'd help most, used to sort Boss Loot's item cards. `upgrade_pct` is None
    for a dps raider entry with no current-gear dps to compare against (rare); treated as 0 so it
    still sorts, just last among items that do have a real number.
    """
    return (
        max((r.get("upgrade_pct") or 0.0) for r in item["raiders"])
        if item["raiders"]
        else 0.0
    )


def _merge_duplicate_items(items: list[dict]) -> list[dict]:
    """Merges DPS and healer item entries that share the same real item_id into one card (a raid
    item can be BIS for both a DPS raider's own sim and a healer's QE Live result, e.g. a shared
    trinket): item.kind was moved onto each raider entry (see _raider_slot_bis_entries/
    _healer_bis_drops) specifically so a merged card can hold both kinds of raider at once.
    Metadata (icon/item_level/tier/two_handed) is filled in from whichever source has it, since
    DPS/healer sims don't always resolve the same fields (e.g. QE Live's DOM has no two_handed
    flag). Raiders are sorted by upgrade_pct descending within the merged card.
    """
    merged: dict[int, dict] = {}
    order: list[int] = []
    for item in items:
        item_id = item["item_id"]
        if item_id not in merged:
            merged[item_id] = {**item, "raiders": list(item["raiders"])}
            order.append(item_id)
        else:
            merged[item_id]["raiders"].extend(item["raiders"])
            for key in ("icon", "item_level", "tier", "two_handed"):
                if not merged[item_id].get(key) and item.get(key):
                    merged[item_id][key] = item[key]
    for item in merged.values():
        item["raiders"].sort(key=lambda r: -(r.get("upgrade_pct") or 0.0))
    return [merged[i] for i in order]


def _bucket_items_for_tier(
    tier: Tier,
    items_by_id: dict[int, dict],
    healer_items_by_id: dict[int, dict],
) -> tuple[dict[int, list[dict]], list[dict]]:
    """Sorts one difficulty track's items into this tier's bosses (keyed by boss id) plus a
    catch-all other_drops list, matching the instance half of an item's source_label against
    Tier.name (same case-insensitive idiom as _setup_boss_order above). An item whose instance
    doesn't match this tier is skipped: expected for a stale prior-season sim that hasn't been
    purged yet (see _boss_loot_context), or simply an item from a different tier.

    `healer_items_by_id` (from _healer_bis_drops) is merged in the same way: matched directly
    against `Boss.name` (a healer item's bare `source` has no raid-tier prefix to parse the way
    source_label does, see QeUpgradeFinderSim's docstring). A healer item that doesn't match a
    boss in this tier (dungeon/profession/blank source) is dropped entirely rather than added to
    other_drops: consistent with DPS crafted-source sims, which _boss_loot_context already
    excludes from this tab the same way.
    """
    boss_by_name = {b.name.lower(): b for b in tier.bosses}
    items_by_boss_id: dict[int, list[dict]] = {b.id: [] for b in tier.bosses}
    other_drops: list[dict] = []
    for item in items_by_id.values():
        if not item["raiders"]:
            # Nobody actually needs this one (either nobody's sim puts it near BIS, or everyone
            # who'd want it is already covered): the boss-loot view is now purely "who has a
            # real upgrade available," so skip it rather than showing an empty card.
            continue
        parts = _source_label_parts(item["source_label"])
        if parts is None:
            continue
        instance_name, boss_name = parts
        if instance_name.strip().lower() != tier.name.strip().lower():
            continue
        boss = boss_by_name.get(boss_name.lower()) if boss_name else None
        if boss is not None:
            items_by_boss_id[boss.id].append(item)
        else:
            other_drops.append(item)

    for item in healer_items_by_id.values():
        if not item["raiders"]:
            continue
        boss = boss_by_name.get((item["source"] or "").strip().lower())
        if boss is not None:
            items_by_boss_id[boss.id].append(item)

    return items_by_boss_id, other_drops


def _difficulty_bucket(items: list[dict]) -> dict | None:
    """Wraps a difficulty track's merged/sorted items into the {items, bis_piece_count} shape
    the boss-loot template renders one badge from, or None if this track has nothing to show for
    this boss/other_drops bucket: lets the template skip an empty Heroic/Mythic badge and
    subsection entirely rather than rendering one with a "0" count.
    """
    if not items:
        return None
    return {"items": items, "bis_piece_count": sum(len(i["raiders"]) for i in items)}


def _bucket_items_by_boss(
    tiers: list[Tier],
    mythic_items_by_id: dict[int, dict],
    heroic_items_by_id: dict[int, dict],
    healer_items_by_id: dict[int, dict] | None = None,
) -> list[dict]:
    """Groups mythic_items_by_id/heroic_items_by_id (each from _raider_bis_drops, run
    separately per raid difficulty track: see _boss_loot_context) into per-tier boss/
    other_drops buckets, each holding an independent Mythic and Heroic sub-bucket so an officer
    can see at a glance which bosses are worth killing on which difficulty. Healer items are
    split the same way, via each item's own `difficulty` tag (see
    web/routers/raid.py:_upsert_qe_sim/_healer_bis_drops): an untagged healer item (no
    `difficulty` at all, e.g. it was ingested before QE Live's Raid Difficulty picker was
    confirmed single-select) still falls back to the Mythic sub-bucket rather than disappearing.

    A raid item's Heroic version is only surfaced here if it's still a real upgrade over a
    raider's actual current gear (the same is_covered check _raider_bis_drops already applies) --
    so once a raider's current gear already includes the Mythic version of an item (or anything
    else as good), the Heroic entry drops out on its own with no extra "only show Heroic if
    Mythic is BIS" special-casing needed.
    """
    healer_items_by_id = healer_items_by_id or {}
    healer_mythic_items_by_id = {
        item_id: item
        for item_id, item in healer_items_by_id.items()
        if item.get("difficulty") != "heroic"
    }
    healer_heroic_items_by_id = {
        item_id: item
        for item_id, item in healer_items_by_id.items()
        if item.get("difficulty") == "heroic"
    }
    sections = []
    for tier in tiers:
        mythic_by_boss_id, mythic_other = _bucket_items_for_tier(
            tier, mythic_items_by_id, healer_mythic_items_by_id
        )
        heroic_by_boss_id, heroic_other = _bucket_items_for_tier(
            tier, heroic_items_by_id, healer_heroic_items_by_id
        )

        bosses = []
        for boss in tier.bosses:
            mythic_bucket = _difficulty_bucket(
                sorted(
                    _merge_duplicate_items(mythic_by_boss_id[boss.id]),
                    key=lambda i: (-_item_max_upgrade_pct(i), i["name"]),
                )
            )
            heroic_bucket = _difficulty_bucket(
                sorted(
                    _merge_duplicate_items(heroic_by_boss_id[boss.id]),
                    key=lambda i: (-_item_max_upgrade_pct(i), i["name"]),
                )
            )
            if mythic_bucket is None and heroic_bucket is None:
                continue
            bosses.append(
                {"boss": boss, "mythic": mythic_bucket, "heroic": heroic_bucket}
            )

        other_drops_mythic = _difficulty_bucket(
            sorted(
                _merge_duplicate_items(mythic_other),
                key=lambda i: (-_item_max_upgrade_pct(i), i["name"]),
            )
        )
        other_drops_heroic = _difficulty_bucket(
            sorted(
                _merge_duplicate_items(heroic_other),
                key=lambda i: (-_item_max_upgrade_pct(i), i["name"]),
            )
        )
        sections.append(
            {
                "tier": tier,
                "bosses": bosses,
                "other_drops_mythic": other_drops_mythic,
                "other_drops_heroic": other_drops_heroic,
            }
        )
    return sections


def _bucket_items_by_dungeon(
    dungeon_names: list[str],
    items_by_id: dict[int, dict],
    healer_items_by_id: dict[int, dict] | None = None,
) -> list[dict]:
    """Same idea as _bucket_items_by_boss, but for Mythic+ dungeons: there's no DB model for a
    dungeon (unlike Tier/Boss), so `dungeon_names` is just whatever distinct
    DroptimizerSim.dungeon values are actually present among ingested M+ sims, and items are
    grouped flat per dungeon rather than further split by boss/trash-mob within it.

    `healer_items_by_id` (from _healer_bis_drops) is merged into the matching dungeon's section
    by comparing its bare `source` against `dungeon_names` directly (case-insensitive) --
    deliberately an exact-match-or-drop policy, not a fuzzy one: fabricating a new one-item
    "dungeon" section for every distinct healer `source` string would create a section per
    profession too (Leatherworking, Jewelcrafting, ...), which isn't a dungeon at all. A healer
    item whose source isn't one of `dungeon_names` (profession/blank/no DPS M+ sim yet to name
    that dungeon) is dropped from this tab, same policy as _bucket_items_by_boss.
    """
    healer_items_by_id = healer_items_by_id or {}
    sections = []
    for dungeon in sorted(dungeon_names):
        items = [
            item
            for item in items_by_id.values()
            if item["raiders"]
            and (parts := _source_label_parts(item["source_label"])) is not None
            and parts[0].strip().lower() == dungeon.strip().lower()
        ]
        items += [
            item
            for item in healer_items_by_id.values()
            if item["raiders"]
            and (item["source"] or "").strip().lower() == dungeon.strip().lower()
        ]
        if not items:
            continue
        items = _merge_duplicate_items(items)
        items.sort(key=lambda i: (-_item_max_upgrade_pct(i), i["name"]))
        sections.append(
            {
                "dungeon": dungeon,
                "items": items,
                "bis_piece_count": sum(len(i["raiders"]) for i in items),
            }
        )
    return sections


def _healer_bis_drops(healer_bis: list[dict]) -> dict[int, dict]:
    """Item id -> {item metadata, raiders: [...]} for every healer's QE Live upgrade candidate
    (already computed per-raider by _healer_bis_context): the healer equivalent of
    _raider_bis_drops, merged into the same boss/dungeon buckets DPS items use (see
    _bucket_items_by_boss/_bucket_items_by_dungeon) rather than a separate section. Unlike the
    DPS side there's no `equipped_raiders` bucket: QE Live never reports a downgrade (every
    non-upgrade candidate floors to perc_diff=0, see QeUpgradeFinderSim's docstring), so a real
    upgrade item in a raider's `upgrades` list is by definition something they don't have yet --
    there's no separate "covered by something as good" case to track. `upgrades` also carries a
    synthetic `is_current` entry per equipped item (see _healer_bis_context, mirroring
    DroptimizerSim's own is_current entries): skipped here, since the Boss Loot tab is about
    who's missing an upgrade, not who already has something equipped. Also restricted to
    `is_bis` candidates (within BIS_MATCH_THRESHOLD_PCT of that slot's own best genuine gain, see
    _healer_bis_context): otherwise every one of a slot's real-but-lesser upgrades (e.g. a #4/#5
    pick trailing the top by a fraction of a percent from a much larger one) would clutter the
    tab, same rationale as the DPS side's own _bis_item_ids_for_slot filter.

    finger1/finger2 (and trinket1/trinket2) rows share the same underlying candidate pool (see
    HEALER_SLOT_ORDER/_HEALER_QE_SLOT), so the same real item can appear in both rows for one
    raider: deduped by (raider, item_id) the same way _raider_bis_drops dedupes DPS's own
    paired-slot candidates, so a raider isn't listed twice under one item just because both of
    their ring/trinket slots independently surfaced it.
    """
    items_by_id: dict[int, dict] = {}
    seen_raider_items: set[tuple[int, int]] = set()
    for hb in healer_bis:
        for row in hb["rows"]:
            for item in row["upgrades"]:
                if item.get("is_current"):
                    # A "currently equipped" entry (see _healer_bis_context) isn't something
                    # this raider needs: the Boss Loot tab is about who's missing an upgrade.
                    continue
                if not item.get("is_bis"):
                    # A real upgrade, but not close enough to this slot's own best candidate to
                    # count as the actual BIS pick: see _healer_bis_context's is_bis tagging.
                    continue
                key = (hb["raider"].id, item["item_id"])
                if key in seen_raider_items:
                    continue
                seen_raider_items.add(key)
                bucket = items_by_id.setdefault(
                    item["item_id"],
                    {
                        "item_id": item["item_id"],
                        "name": item["name"],
                        "icon": item["icon"],
                        "item_level": item["item_level"],
                        "slot": item["slot"],
                        "source": item["source"],
                        "tier": item.get("tier", False),
                        # "mythic"/"heroic" for a raid item (see _upsert_qe_sim), absent for
                        # Mythic+/crafted/delves: read by _bucket_items_by_boss to route a
                        # Heroic-tagged item into the Heroic sub-bucket instead of always Mythic.
                        "difficulty": item.get("difficulty"),
                        "raiders": [],
                    },
                )
                bucket["raiders"].append(
                    {
                        "raider": hb["raider"],
                        "kind": "healer",
                        "perc_diff": item["perc_diff"],
                        "upgrade_pct": item["perc_diff"],
                        "hps_diff": item.get("hps_diff", 0.0),
                        # The physical slot this evaluation came from (finger1/finger2,
                        # trinket1/trinket2: see HEALER_SLOT_ORDER), not the generic slot in
                        # `item["slot"]`/the bucket above: real candidates keep QE's own generic
                        # slot (both rings share one candidate pool, see _HEALER_QE_SLOT), so this
                        # is the only place that says which of the raider's own two physical
                        # slots this row was actually evaluated against.
                        "slot": row["slot"],
                        # From RaiderCurrentGear: what this raider actually has equipped in
                        # *this* row's own slot (see _healer_bis_context's row.current), so the
                        # Boss Loot card can show it the same way the DPS side shows an "Equipped"
                        # item next to each candidate. Unlike DPS there's no dps/percent number
                        # for the equipped item itself: QE Live's candidate list never includes
                        # a synthetic "keep as-is" entry the way Droptimizer does: so this is
                        # name/ilvl only, no delta.
                        "current": row["current"],
                        "gear_changed_since_sim": row["gear_changed_since_sim"],
                    }
                )
    return items_by_id


async def _boss_loot_context(
    session: AsyncSession, healer_bis: list[dict]
) -> dict[str, Any]:
    """Data for /raid/'s Boss Loot tab: the tier list itself is scoped to the current season
    (shared/season_resolution.py:current_season), silently -- no season selector like Kills/
    Surveys/BoEs, since officers have no reason to browse a past season's Boss Loot view. `season`
    is only ever None if no Tier rows exist at all yet, in which case every tier is shown rather
    than filtering to nothing (mirrors web/season.py:resolve_season's own None handling).

    The sims themselves still aren't filtered by season on top of that: DroptimizerSim has no
    season dimension of its own. A combined-tile raid sim (raid_instance_id is Raidbots' own
    negative sentinel for that season's tile, see DroptimizerSim's docstring) self-replaces as
    officers re-sim into the next season's tile, but M+ dungeon sims and individually-tiled raid
    sims (e.g. a mid-season raid with its own source tile, see DroptimizerSim's docstring) don't:
    their `dungeon`/`raid_instance_id` identity means a new season's sim never overwrites the old
    one. Officers are expected to use /admin/'s "Purge all sims" at the start of a new season, so
    in practice only the current season's tiers ever have live sim data to show regardless.
    """
    season = await current_season(session)
    tiers_query = (
        select(Tier).options(selectinload(Tier.bosses)).order_by(Tier.order, Tier.name)
    )
    if season is not None:
        tiers_query = tiers_query.where(Tier.season_id == season.id)
    tiers = list(await session.scalars(tiers_query))

    raiders = list(
        await session.scalars(
            select(Raider)
            .where(Raider.is_active == True)  # noqa: E712
            .order_by(Raider.character_name)
        )
    )
    raider_ids = [r.id for r in raiders]

    sims = (
        list(
            await session.scalars(
                select(DroptimizerSim).where(
                    DroptimizerSim.source == "raid",
                    DroptimizerSim.track.ilike("%mythic%"),
                    DroptimizerSim.raider_id.in_(raider_ids),
                )
            )
        )
        if raiders
        else []
    )
    raider_sims_by_id: dict[int, list[DroptimizerSim]] = {}
    for sim in sims:
        raider_sims_by_id.setdefault(sim.raider_id, []).append(sim)

    # Heroic-track raid sims, kept in their own per-raider ranking rather than merged with the
    # Mythic ones above: a Heroic item should only surface on this tab if it's still a real
    # upgrade over a raider's actual current gear (see _bucket_items_by_boss's docstring), not
    # merely because it scores lower than something Mythic-track.
    heroic_sims = (
        list(
            await session.scalars(
                select(DroptimizerSim).where(
                    DroptimizerSim.source == "raid",
                    DroptimizerSim.track == "raid-heroic",
                    DroptimizerSim.raider_id.in_(raider_ids),
                )
            )
        )
        if raiders
        else []
    )
    raider_heroic_sims_by_id: dict[int, list[DroptimizerSim]] = {}
    for sim in heroic_sims:
        raider_heroic_sims_by_id.setdefault(sim.raider_id, []).append(sim)

    # Mirrors the raid query above but for Mythic+: all of a raider's dungeon sims (across
    # every dungeon they've been simmed for) are combined into one per-slot ranking, same as the
    # raid side normally only ever has one raid-mythic sim. Droptimizer's own candidate list
    # already spans every source it knows about regardless of which dungeon was simmed, so this
    # just needs *a* M+ sim to exist; _bucket_items_by_dungeon does the actual per-dungeon
    # attribution afterward by matching each item's own source_label.
    mplus_sims = (
        list(
            await session.scalars(
                select(DroptimizerSim).where(
                    DroptimizerSim.source == "mythicplus",
                    DroptimizerSim.dungeon.isnot(None),
                    DroptimizerSim.raider_id.in_(raider_ids),
                )
            )
        )
        if raiders
        else []
    )
    raider_mplus_sims_by_id: dict[int, list[DroptimizerSim]] = {}
    dungeon_names: set[str] = set()
    for sim in mplus_sims:
        raider_mplus_sims_by_id.setdefault(sim.raider_id, []).append(sim)
        dungeon_names.add(sim.dungeon)

    current_gear_rows = (
        list(
            await session.scalars(
                select(RaiderCurrentGear).where(
                    RaiderCurrentGear.raider_id.in_(raider_ids)
                )
            )
        )
        if raiders
        else []
    )
    current_by_raider: dict[int, dict[str, RaiderCurrentGear]] = {}
    for row in current_gear_rows:
        current_by_raider.setdefault(row.raider_id, {})[row.slot] = row

    items_by_id = _raider_bis_drops(raiders, raider_sims_by_id, current_by_raider)
    heroic_items_by_id = _raider_bis_drops(
        raiders, raider_heroic_sims_by_id, current_by_raider
    )
    mplus_items_by_id = _raider_bis_drops(
        raiders, raider_mplus_sims_by_id, current_by_raider
    )
    healer_items_by_id = _healer_bis_drops(healer_bis)
    return {
        "loot_tier_sections": _bucket_items_by_boss(
            tiers, items_by_id, heroic_items_by_id, healer_items_by_id
        ),
        "loot_dungeon_sections": _bucket_items_by_dungeon(
            list(dungeon_names), mplus_items_by_id, healer_items_by_id
        ),
    }


async def _nsrt_context(session: AsyncSession) -> dict[str, Any]:
    """Data for /raid/'s super-admin-only NSRT tab (see raid_index): v1/groundwork only -- a
    boss+difficulty picker over the current season's bosses, no note builder yet. Only computed
    when the real (non-impersonated) user is a super admin, so it costs nothing on every other
    officer's page load.
    """
    season = await current_season(session)
    tiers_query = (
        select(Tier).options(selectinload(Tier.bosses)).order_by(Tier.order, Tier.name)
    )
    if season is not None:
        tiers_query = tiers_query.where(Tier.season_id == season.id)
    tiers = list(await session.scalars(tiers_query))
    return {
        "nsrt_tiers": tiers,
        "nsrt_difficulties": ("Mythic", "Heroic", "Normal"),
    }


async def _index_context(
    request: Request,
    session: AsyncSession,
    user: dict,
    show_all: bool = False,
) -> dict[str, Any]:
    raids = list(
        await session.scalars(select(WowAuditRaid).order_by(WowAuditRaid.date))
    )
    for raid in raids:
        raid.selection_grid = _selection_grid(raid)

    query = select(Raider).order_by(Raider.character_name)
    if not show_all:
        query = query.where(Raider.is_active == True)  # noqa: E712
    raiders = list(await session.scalars(query))

    all_raiders = list(
        await session.scalars(
            select(Raider)
            .where(Raider.is_active == True)  # noqa: E712
            .order_by(Raider.character_name)
        )
    )

    app_settings = await get_app_settings(session)

    # DroptimizerSim is never populated for a healer role (Raidbots automation excludes the 7
    # healer specs entirely, see bot/raidbots_automation.py:NON_DPS_SPEC_NAMES): excluding
    # healer-role raiders here too means the BIS tab's single chip bar (bis_chips below) shows
    # each raider exactly once, as whichever card shape (DPS or Healer) actually applies to them,
    # rather than a healer also appearing in the DPS list showing a permanently-empty "no sim"
    # card.
    dps_bis_ctx = await _bis_context(
        session, [r for r in all_raiders if r.role != "healer"]
    )
    healer_bis_ctx = await _healer_bis_context(session, all_raiders)

    # One combined, alphabetically-ordered chip bar/panel set for the BIS tab: a raider is
    # either DPS or healer, never both, so there's no dedup concern merging the two lists this
    # way; the template branches each panel's content on `kind`.
    bis_chips = sorted(
        [
            {"kind": "dps", "raider": rb["raider"], "data": rb}
            for rb in dps_bis_ctx["raider_bis"]
        ]
        + [
            {"kind": "healer", "raider": hb["raider"], "data": hb}
            for hb in healer_bis_ctx["healer_bis"]
        ],
        key=lambda chip: chip["raider"].character_name,
    )

    real_user = get_real_user(request)

    return {
        "request": request,
        "user": user,
        "raids": raids,
        "raiders": raiders,
        "show_all": show_all,
        "class_specs": CLASS_SPECS,
        "stats": _roster_stats(all_raiders),
        "raid_bis_ingest_enabled": app_settings.raid_bis_ingest_enabled,
        "bis_match_threshold_pct": BIS_MATCH_THRESHOLD_PCT,
        "bis_chips": bis_chips,
        **await _boss_loot_context(session, healer_bis_ctx["healer_bis"]),
        # NSRT tab: hidden/unreachable during an active impersonation, same as /admin/'s own nav
        # link (checked against the real identity, not the impersonated one -- see
        # web/deps.py:require_real_super_admin) -- an impersonating super admin sees exactly what
        # the impersonated officer would see.
        "is_real_super_admin": bool(real_user and real_user.get("is_super_admin")),
        **(
            await _nsrt_context(session)
            if real_user and real_user.get("is_super_admin")
            else {}
        ),
    }


@router.get("/", response_class=HTMLResponse)
async def raid_index(
    request: Request,
    show_all: bool = False,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    return templates.TemplateResponse(
        "raid/index.html",
        await _index_context(request, session, user, show_all),
    )


async def _sync_raids(session: AsyncSession, client: httpx.AsyncClient) -> str:
    """Upserts WowAuditRaid rows from wowaudit's upcoming-raids API. Returns a summary string,
    raising httpx.HTTPError on failure so the caller can report it.
    """
    existing = list(
        await session.scalars(select(WowAuditRaid).order_by(WowAuditRaid.date))
    )
    upcoming = await fetch_upcoming_raids(client)
    details = [
        await fetch_raid_detail(client, raid["id"])
        for raid in upcoming[:UPCOMING_RAID_DAYS]
    ]

    now = datetime.now(timezone.utc)
    existing_by_wowaudit_id = {row.wowaudit_id: row for row in existing}
    fetched_ids = {raid["id"] for raid in details}

    # Upsert by wowaudit_id rather than delete-all-then-insert, so an officer's boss_order
    # override (set via the reorder arrows in /raid/{id}) survives a re-sync instead of
    # being wiped every time.
    for raid in details:
        row = existing_by_wowaudit_id.get(raid["id"])
        if row is None:
            row = WowAuditRaid(wowaudit_id=raid["id"])
            session.add(row)
        row.date = raid["date"]
        row.start_time = raid["start_time"]
        row.end_time = raid["end_time"]
        row.instance = raid["instance"]
        row.difficulty = raid["difficulty"]
        row.signups = raid["signups"]
        row.encounters = raid["encounters"]
        row.synced_at = now

    # Drop raids that have fallen out of the upcoming window (e.g. already happened).
    for row in existing:
        if row.wowaudit_id not in fetched_ids:
            await session.delete(row)

    return f"Synced {len(details)} upcoming raid{'s' if len(details) != 1 else ''}."


async def _sync_roster(session: AsyncSession, client: httpx.AsyncClient) -> str:
    """Upserts Raider rows from wowaudit's tracked-characters API. Returns a summary string,
    raising httpx.HTTPError on failure so the caller can report it.
    """
    characters = await fetch_characters(client)
    # wowaudit tracks each raider's alts alongside their main under the same team roster
    # (rank: "Main" | "Alt"). Only mains belong in our roster, so an alt filtered out here
    # is treated the same as one no longer in wowaudit's list below: deactivated if it was
    # previously synced in error.
    characters = [c for c in characters if c["rank"] == "Main"]

    existing = list(await session.scalars(select(Raider)))
    existing_by_name = {r.character_name: r for r in existing}
    fetched_names = {c["name"] for c in characters}

    for char in characters:
        realm_slug = slugify_realm(char["realm"])
        raider = existing_by_name.get(char["name"])
        if raider is None:
            raider = Raider(
                character_name=char["name"],
                wowaudit_id=char["id"],
                realm_slug=realm_slug,
                wow_class=char["class"],
                role=CLASS_DEFAULT_ROLE.get(char["class"], "melee"),
            )
            session.add(raider)
        else:
            raider.wowaudit_id = char["id"]
            raider.realm_slug = realm_slug
            raider.wow_class = char["class"]
            raider.is_active = True
            raider.deactivated_at = None

    # wowaudit's tracked characters are the real raid roster: anyone no longer in that
    # list has left the roster, same as clicking Deactivate manually.
    deactivated = 0
    now = datetime.now(tz=timezone.utc)
    for raider in existing:
        if raider.is_active and raider.character_name not in fetched_names:
            raider.is_active = False
            raider.deactivated_at = now
            raider.discord_id = None
            raider.discord_tag = None
            raider.feedback_channel_id = None
            deactivated += 1

    msg = f"Synced {len(characters)} raiders from wowaudit."
    if deactivated:
        msg += f" {deactivated} deactivated (no longer tracked)."
    return msg


async def run_wowaudit_sync(session: AsyncSession) -> tuple[str, str]:
    """Runs `_sync_raids`/`_sync_roster` in one request against one shared `httpx.AsyncClient`,
    same as `/raid/sync-all` below. Also called nightly (`bot/cogs/sync_kills.py:
    run_nightly_sync`), since raiders' `wowaudit_id` needs to stay current for the post-sim
    wowaudit wishlist upload (`sync_droptimizer_sims.py`/`sync_qe_upgrade_finder.py`) to have
    anything to match against -- previously that only ever got refreshed by an officer clicking
    the manual Sync button. Raises `httpx.HTTPError` on failure, same as `_sync_raids`/
    `_sync_roster`; does not commit, callers should do so once the caller-side error branches are
    clear.
    """
    async with httpx.AsyncClient(timeout=15) as client:
        raids_msg = await _sync_raids(session, client)
        roster_msg = await _sync_roster(session, client)
    return raids_msg, roster_msg


@router.post("/sync-all", response_model=None)
async def sync_all(
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    try:
        raids_msg, roster_msg = await run_wowaudit_sync(session)
    except httpx.HTTPStatusError as exc:
        error = f"wowaudit API error: {exc.response.status_code} {exc.response.text}"
        return RedirectResponse(_err("/raid/", error), status_code=303)
    except httpx.HTTPError as exc:
        return RedirectResponse(
            _err("/raid/", f"Could not reach wowaudit: {exc}"), status_code=303
        )

    await session.commit()
    return RedirectResponse(_ok("/raid/", f"{raids_msg} {roster_msg}"), status_code=303)


@router.post("/roster/{raider_id}/role")
async def update_role(
    raider_id: int,
    role: str = Form(...),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    if role not in VALID_ROLES:
        raise HTTPException(status_code=422, detail="Invalid role")
    raider = await session.get(Raider, raider_id)
    if raider is None:
        raise HTTPException(status_code=404, detail="Raider not found")
    raider.role = role
    await session.commit()
    return RedirectResponse(
        _ok("/raid/", f"{raider.character_name}'s role set to {role.title()}"),
        status_code=303,
    )


@router.post("/roster/{raider_id}/sim-spec", response_model=None)
async def update_sim_spec(
    raider_id: int,
    sim_spec: str = Form(""),
    fragment: str = Form(""),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse | JSONResponse:
    raider = await session.get(Raider, raider_id)
    if raider is None:
        raise HTTPException(status_code=404, detail="Raider not found")
    if sim_spec and sim_spec not in CLASS_SPECS.get(raider.wow_class, []):
        raise HTTPException(status_code=422, detail="Invalid spec for this class")
    raider.sim_spec = sim_spec or None
    await session.commit()
    msg = (
        f"{raider.character_name}'s sim spec set to {sim_spec}"
        if sim_spec
        else f"{raider.character_name}'s sim spec cleared"
    )
    if fragment:
        html = templates.get_template(
            "raid/_sim_spec_cell.html"
        ).module.render_sim_spec_cell(raider, CLASS_SPECS)
        return JSONResponse({"html": html, "toast": msg, "toast_type": "success"})
    return RedirectResponse(_ok("/raid/", msg), status_code=303)


@router.post("/roster/{raider_id}/unlink")
async def unlink_raider(
    raider_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    raider = await session.get(Raider, raider_id)
    if raider is None:
        raise HTTPException(status_code=404, detail="Raider not found")
    raider.discord_id = None
    raider.discord_tag = None
    raider.feedback_channel_id = None
    await session.commit()
    return RedirectResponse("/raid/", status_code=303)


@router.post("/roster/{raider_id}/refresh-gear")
async def refresh_gear(
    raider_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    """Forces a fresh Blizzard gear/race/level pull for one raider (sync_raider_gear_and_profile,
    the same per-raider work the 2-hourly checks sync does for everyone) rather than waiting
    for the next cycle: for an officer about to run/test a Droptimizer sim who wants this raider's
    RaiderCurrentGear/race/level current right now.
    """
    raider = await session.get(Raider, raider_id)
    if raider is None:
        raise HTTPException(status_code=404, detail="Raider not found")

    try:
        token = await get_token()
    except httpx.HTTPError as exc:
        return RedirectResponse(
            _err("/raid/#bis", f"Could not reach Blizzard: {exc}"), status_code=303
        )

    async with httpx.AsyncClient(timeout=15) as client:
        items_touched = await sync_raider_gear_and_profile(
            client, token, session, raider
        )
    await session.commit()
    return RedirectResponse(
        _ok(
            "/raid/#bis",
            f"Refreshed {raider.character_name}'s gear ({items_touched} items).",
        ),
        status_code=303,
    )


@router.post("/roster/{raider_id}/link-discord", response_model=None)
async def link_discord(
    raider_id: int,
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    raider = await session.get(Raider, raider_id)
    if raider is None:
        raise HTTPException(status_code=404, detail="Raider not found")

    async with httpx.AsyncClient(timeout=15) as client:
        candidates = await find_feedback_channel_candidates(
            client, raider.character_name
        )

    if not candidates:
        msg = (
            f"No Feedbacks channel found for {raider.character_name}, pick from the "
            "unclaimed list below."
            if candidates is None
            else f"No non-officer member found with access to {raider.character_name}'s "
            "Feedbacks channel, pick from the unclaimed list below."
        )
        return _discord_cell_fragment(
            raider, True, await _unclaimed_candidates(session), msg, "info"
        )
    if len(candidates) > 1:
        msg = (
            f"{len(candidates)} members have access to {raider.character_name}'s "
            "Feedbacks channel, pick the right one below."
        )
        return _discord_cell_fragment(
            raider, True, await _unclaimed_candidates(session), msg, "info"
        )

    discord_id = candidates[0]["id"]
    already_used = await session.scalar(
        select(Raider).where(Raider.discord_id == discord_id, Raider.id != raider.id)
    )
    if already_used is not None:
        error = f"Discord user is already linked to {already_used.character_name}."
        return _discord_cell_fragment(raider, False, [], error, "error")

    raider.discord_id = discord_id
    raider.discord_tag = candidates[0]["tag"]
    raider.feedback_channel_id = candidates[0]["channel_id"]
    await session.commit()
    return _discord_cell_fragment(
        raider,
        False,
        [],
        f"Linked {raider.character_name} via feedback channel.",
        "success",
    )


@router.post("/roster/{raider_id}/link-discord-pick", response_model=None)
async def link_discord_pick(
    raider_id: int,
    discord_id: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    """Links a raider to one of the candidates shown by the unclaimed-members picker (see
    find_unclaimed_feedback_members), offered when "Link via feedback channel" can't
    resolve to exactly one candidate on its own.
    """
    raider = await session.get(Raider, raider_id)
    if raider is None:
        raise HTTPException(status_code=404, detail="Raider not found")

    already_used = await session.scalar(
        select(Raider).where(Raider.discord_id == discord_id, Raider.id != raider.id)
    )
    if already_used is not None:
        error = f"Discord user is already linked to {already_used.character_name}."
        return _discord_cell_fragment(
            raider, True, await _unclaimed_candidates(session), error, "error"
        )

    candidates = await _unclaimed_candidates(session)
    match = next((c for c in candidates if c["id"] == discord_id), None)
    if match is None:
        error = "That Discord user is no longer an unclaimed candidate; not linked."
        return _discord_cell_fragment(raider, True, candidates, error, "error")

    raider.discord_id = match["id"]
    raider.discord_tag = match["tag"]
    raider.feedback_channel_id = match["channel_id"]
    await session.commit()
    return _discord_cell_fragment(
        raider,
        False,
        [],
        f"Linked {raider.character_name} to @{match['tag']}.",
        "success",
    )


@router.post("/roster/{raider_id}/discord-cell/close", response_model=None)
async def close_discord_cell(
    raider_id: int,
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    """Re-renders the Discord-link cell back to its closed state: the picker's Cancel button,
    which needs *some* server round trip to get the closed-state markup back (rather than
    duplicating that markup client-side in JS), but makes no changes of its own.
    """
    raider = await session.get(Raider, raider_id)
    if raider is None:
        raise HTTPException(status_code=404, detail="Raider not found")
    return _discord_cell_fragment(raider, False, [])


@router.get("/{raid_id}", response_class=HTMLResponse)
async def raid_detail(
    raid_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    raid = await session.get(WowAuditRaid, raid_id)
    if raid is None:
        raise HTTPException(status_code=404, detail="Raid not found")
    setup_order = await _setup_boss_order(session, raid.instance)
    rosters = _encounter_rosters(raid, setup_order)
    return templates.TemplateResponse(
        "raid/detail.html",
        {
            "request": request,
            "user": user,
            "raid": raid,
            "rosters": rosters,
            "swaps": _swap_list(rosters),
        },
    )


async def _upsert_qe_sim(
    session: AsyncSession,
    raider: Raider,
    simmed_at: datetime,
    uf_settings: dict,
    slot_items: list[dict],
    raid_difficulty: str = "mythic",
    report_id: str | None = None,
) -> QeUpgradeFinderSim:
    """Upserts `slot_items` (bot/qe_automation.py:scrape_upgrades_by_slot's DOM-scraped, tier
    -annotated results) into QeUpgradeFinderSim. Shared between
    scripts/run_qe_upgrade_finder.py's automated flow and _ingest_qe_report's manual-paste flow
    below, so both paths write the exact same shape -- `spec` deliberately comes from
    `raider.sim_spec` (our own roster data), not the source report's own embedded spec string, so
    a raider's QeUpgradeFinderSim.spec stays consistent regardless of which ingestion path last
    touched it.

    `raid_difficulty` ("mythic" or "heroic", see bot.qe_automation.RAID_DIFFICULTIES) is stamped
    as a `difficulty` key onto whichever of `slot_items` are raid-sourced (matched against every
    known `Boss.name`, case-insensitively, the same idiom _bucket_items_for_tier already uses for
    display-time healer-item matching) -- QE Live's Upgrade Finder is single-select on raid
    difficulty as of a confirmed live UI change (see bot/qe_automation.py:_select_raid_difficulty),
    so a Mythic run and a Heroic run are two separate submissions whose raid results need to
    coexist rather than one overwriting the other, mirroring DroptimizerSim's own Mythic/Heroic
    raid_instance_id split for DPS. Non-raid items (Mythic+/crafted/delves, QE Live's own "source"
    text not matching any boss) are left untagged, since M+/crafted results aren't difficulty-
    scoped the same way and there's no coexistence problem to solve for them.

    Unlike DroptimizerSim's multi-row-per-track history, this is still a single overwritten row
    per raider (`raider_id` unique) -- not a genuine dual-difficulty schema, just enough to let
    both raid tracks' results live in the same row's `results` list at once: a fresh ingest
    replaces every non-raid item and every raid item tagged with *this* `raid_difficulty`, but
    carries forward any existing raid item tagged with the *other* difficulty untouched. This
    means whichever of the two runs (Mythic/Heroic) happens to ingest last "wins" for the
    non-raid items, which is fine since those aren't meaningfully different between the two raid-
    difficulty submissions in the first place.

    `report_id` (QE Live's own opaque report slug, best-effort/may be None -- see
    bot/qe_automation.py:submit_and_capture_result) is stamped onto whichever of
    mythic_report_id/heroic_report_id matches `raid_difficulty`, only when actually given: a
    failed capture (None) leaves a previously-captured id in place rather than clobbering it,
    same carry-forward idiom as `results` itself.
    """
    now = datetime.now(timezone.utc)
    existing = await session.scalar(
        select(QeUpgradeFinderSim).where(QeUpgradeFinderSim.raider_id == raider.id)
    )
    sim = existing or QeUpgradeFinderSim(raider_id=raider.id)
    sim.character_name = raider.character_name
    sim.wow_class = raider.wow_class
    sim.spec = raider.sim_spec
    sim.simmed_at = simmed_at
    sim.imported_at = now
    sim.uf_settings = uf_settings
    if report_id is not None:
        if raid_difficulty == "mythic":
            sim.mythic_report_id = report_id
        else:
            sim.heroic_report_id = report_id

    boss_names = {name.lower() for name in await session.scalars(select(Boss.name))}
    tagged_items = [
        {**item, "difficulty": raid_difficulty}
        if (item.get("source") or "").strip().lower() in boss_names
        else item
        for item in slot_items
    ]
    carried_over = (
        [
            item
            for item in existing.results
            if item.get("difficulty") and item["difficulty"] != raid_difficulty
        ]
        if existing is not None
        else []
    )
    sim.results = tagged_items + carried_over

    if existing is None:
        session.add(sim)
    return sim


async def _ingest_qe_report(session: AsyncSession, report_url: str) -> RedirectResponse:
    """The manual-paste counterpart to _ingest_droptimizer below, for a QE Live report URL
    (`https://questionablyepic.com/live/upgradereport/<id>`) instead of a Raidbots one --
    dispatched to from the same "Add a Droptimizer sim" paste form/route based on which platform
    the pasted URL belongs to (see ingest_sim). Meaningfully heavier than the Raidbots path: QE
    Live has no fetchable JSON report equivalent to Raidbots' data.json for slot/source data (see
    bot/qe_automation.py:fetch_qe_report_summary's docstring), so this launches a real headless
    browser (bot/qe_automation.py:scrape_report_by_id) to read it, on top of the plain HTTP call
    used for character/spec attribution.
    """
    report_id = extract_qe_report_id(report_url)
    if report_id is None:
        return RedirectResponse(
            _err("/raid/#bis", "Could not parse a QE Live report id from that URL."),
            status_code=303,
        )

    async with httpx.AsyncClient() as client:
        try:
            summary = await fetch_qe_report_summary(client, report_id)
        except QeReportNotFoundError as exc:
            return RedirectResponse(_err("/raid/#bis", str(exc)), status_code=303)
        except httpx.HTTPError as exc:
            return RedirectResponse(
                _err("/raid/#bis", f"Could not reach QE Live: {exc}"), status_code=303
            )

    matched_raider = await session.scalar(
        select(Raider).where(Raider.character_name.ilike(summary["character_name"]))
    )
    if matched_raider is None:
        return RedirectResponse(
            _err(
                "/raid/#bis",
                f"{summary['character_name']} isn't a rostered raider: link or add "
                "them in the Roster tab first.",
            ),
            status_code=303,
        )

    try:
        slot_items = await scrape_report_by_id(report_id)
    except QeSimFailedError as exc:
        return RedirectResponse(_err("/raid/#bis", str(exc)), status_code=303)

    try:
        item_token = await get_token()
    except httpx.HTTPError:
        item_token = None
    tier_cache: dict[int, bool] = {}
    async with httpx.AsyncClient(timeout=15) as item_client:
        slot_items = await annotate_tier(
            slot_items, tier_cache, item_client, item_token
        )

    try:
        simmed_at = parsedate_to_datetime(summary["simmed_at"])
    except (KeyError, TypeError, ValueError):
        simmed_at = datetime.now(timezone.utc)

    # raid_difficulty defaults to "mythic": a pasted report has no reliable way to tell us which
    # Raid Difficulty tile the officer had selected on QE Live (getUpgradeReport.php's summary
    # doesn't expose it, see fetch_qe_report_summary's docstring), so this assumes the common
    # case rather than guessing. An officer who specifically wants a Heroic-track paste ingested
    # should still be able to via the automated flow's own difficulty-scoped submissions.
    await _upsert_qe_sim(
        session, matched_raider, simmed_at, {}, slot_items, report_id=report_id
    )
    await session.commit()
    return RedirectResponse(
        _ok(
            "/raid/#bis",
            # QE's own `spec` field already combines class + spec (e.g. "Mistweaver Monk"),
            # unlike Droptimizer's separate wow_class/spec: no wow_class prefix needed here.
            f"Ingested QE Live report for {matched_raider.character_name}, {summary['spec']}.",
        ),
        status_code=303,
    )


async def _ingest_droptimizer(
    session: AsyncSession,
    report_url: str,
) -> RedirectResponse:
    report_id = extract_report_id(report_url)
    if report_id is None:
        return RedirectResponse(
            _err("/raid/#bis", "Could not parse a report id from that URL."),
            status_code=303,
        )

    async with httpx.AsyncClient() as client:
        try:
            data = await fetch_droptimizer_report(client, report_id)
        except ReportNotFoundError as exc:
            return RedirectResponse(_err("/raid/#bis", str(exc)), status_code=303)
        except httpx.HTTPError as exc:
            return RedirectResponse(
                _err("/raid/#bis", f"Could not reach Raidbots: {exc}"), status_code=303
            )

    try:
        parsed = parse_droptimizer_report(data)
    except NotADroptimizerError as exc:
        return RedirectResponse(_err("/raid/#bis", str(exc)), status_code=303)

    # Attribute automatically from the report's own character name rather than asking the
    # officer to pick from a dropdown: every sim must belong to a real rostered raider now
    # that spec-reference sims are gone.
    matched_raider = await session.scalar(
        select(Raider).where(Raider.character_name.ilike(parsed["character_name"]))
    )
    if matched_raider is None:
        return RedirectResponse(
            _err(
                "/raid/#bis",
                f"{parsed['character_name']} isn't a rostered raider: link or add "
                "them in the Roster tab first.",
            ),
            status_code=303,
        )

    # Replace any sim that's either the exact same Raidbots report (report_id is globally
    # unique) or the previous active sim for this raider+source+track+dungeon+raid_instance_id
    #: so re-pasting a report replaces it, while a raider's raid/M+/crafted sims, multiple loot
    # tracks within one of those sources (confirmed real: M+ has both "Mythic 10" and "Voidforged
    # (Myth)"; crafted has "Myth Dawncrest" and "Ascendant Voidcore"), each of the 8
    # individually-simmed Mythic+ dungeons (via `dungeon`), and a raid simmed via its own separate
    # source tile rather than the combined "Season N Raids" one (via `raid_instance_id`, see
    # DroptimizerSim's docstring) all coexist instead of clobbering each other (`dungeon`/
    # `raid_instance_id` are None for sources they don't apply to, so those comparisons are a
    # no-op there).
    existing_rows = list(
        await session.scalars(
            select(DroptimizerSim).where(
                or_(
                    DroptimizerSim.report_id == report_id,
                    (DroptimizerSim.raider_id == matched_raider.id)
                    & (DroptimizerSim.source == parsed["source"])
                    & (DroptimizerSim.track == parsed["track"])
                    & (DroptimizerSim.dungeon == parsed["dungeon"])
                    & (DroptimizerSim.raid_instance_id == parsed["raid_instance_id"]),
                )
            )
        )
    )
    for row in existing_rows:
        await session.delete(row)
    if existing_rows:
        await session.flush()

    session.add(
        DroptimizerSim(
            report_id=report_id,
            source=parsed["source"],
            track=parsed["track"],
            dungeon=parsed["dungeon"],
            raid_instance_id=parsed["raid_instance_id"],
            wow_class=parsed["wow_class"],
            spec=parsed["spec"],
            raider_id=matched_raider.id,
            character_name=parsed["character_name"],
            baseline_dps=parsed["baseline_dps"],
            simmed_at=parsed["simmed_at"],
            imported_at=datetime.now(timezone.utc),
            results=parsed["results"],
        )
    )
    await session.commit()
    track_label = (
        f"{parsed['track']}, {parsed['dungeon']}"
        if parsed["dungeon"]
        else parsed["track"]
    )
    return RedirectResponse(
        _ok(
            "/raid/#bis",
            f"Ingested {parsed['source']} ({track_label}) sim for "
            f"{parsed['character_name']}, {parsed['wow_class']} {parsed['spec']}.",
        ),
        status_code=303,
    )


@router.post("/bis/ingest", response_model=None)
async def ingest_sim(
    report_url: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    """One paste form accepts either a Raidbots Droptimizer report URL or a QE Live Upgrade
    Finder report URL, dispatched by which domain the pasted URL belongs to: an officer doesn't
    need to know which tool a given raider was simmed with. Gated on
    AppSetting.raid_bis_ingest_enabled the same way the form itself is hidden, so a stale tab with
    the form still showing can't bypass the toggle. Doesn't gate _ingest_droptimizer/
    _ingest_qe_report themselves, since the automated runs (scripts/run_raidbots_sims.py,
    scripts/run_qe_upgrade_finder.py) call those functions directly, not this route.
    """
    app_settings = await get_app_settings(session)
    if not app_settings.raid_bis_ingest_enabled:
        raise HTTPException(status_code=404, detail="Not found")
    if "questionablyepic.com" in report_url:
        return await _ingest_qe_report(session, report_url)
    return await _ingest_droptimizer(session, report_url)


@router.post("/bis/{sim_id}/delete")
async def delete_bis_sim(
    sim_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    sim = await session.get(DroptimizerSim, sim_id)
    if sim is None:
        raise HTTPException(status_code=404, detail="Sim not found")
    await session.delete(sim)
    await session.commit()
    return RedirectResponse(_ok("/raid/#bis", "Removed sim."), status_code=303)


@router.post("/{raid_id}/boss-order")
async def set_boss_order(
    raid_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> JSONResponse:
    raid = await session.get(WowAuditRaid, raid_id)
    if raid is None:
        raise HTTPException(status_code=404, detail="Raid not found")
    data = await request.json()
    raid.boss_order = [name.lower() for name in data.get("names", [])]
    await session.commit()
    return JSONResponse({"ok": True})
