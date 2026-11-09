"""/checks/ -- officer-facing progress trackers, tabbed client-side (same hash-tab pattern as
/raid/): Kills, Mounts, Vault, and Gear.

No manual sync button on the page: `sync_kills()`, `sync_mounts()`, `sync_vault()` and
`sync_gear()` all run together every 2 hours on the clock
(`bot/cogs/sync_vault.py:run_checks_sync()`, called from `SyncVault.sync_loop` --
kills/mounts/gear used to be nightly-only and were folded into Vault's
existing 2-hour `SYNC_TIMES` schedule rather than keeping two cadences). An officer who wants one
to run immediately uses /admin/'s per-step "Sync ..." buttons instead. A "Last synced ..."
indicator sits next to the page title (`AppSetting.checks_synced_at`,
`shared/app_settings.py:touch_checks_synced_at()`), stamped only once all four steps have
actually run rather than just returned their usual `(0, 0)` "nothing to sync" result -- via a
preflight `get_token()` check, since the sync functions themselves swallow a token failure
per-raider and return `(0, 0)` either way, indistinguishable from "nothing to sync". Rendered
client-side as a relative time ("2 hours ago") with the exact UTC timestamp in the `title`
tooltip.

Kills tab
---------
Mythic boss kill tracker by season. Like every tab here, the `killed`/`not_killed` lists are built
from active raiders whether Discord-linked or not, so a raider dropped from the roster
(deactivated by a /raid/ wowaudit sync) stops appearing automatically: their `RaiderKill` history
isn't deleted, just no longer displayed.

Mounts tab
----------
Standalone mount tracker; want/pass per raider, `has_mount` set by the Blizzard sync only.
`Mount.raider_statuses` is filtered to active raiders only before display (`mount.active_statuses`
below) for the same reason as Kills: a deactivated raider's `MountStatus` rows are kept, not
deleted, but stop showing in the want/don't-care/have lists.

Vault tab
---------
See `WeeklyVault`'s docstring for the sync/model details. The tab shows the 3 most recent weeks
side by side (no season filter needed, since it's always the most recent weeks regardless of
season boundary), table-fixed with a `<colgroup>` so every Raid/M+ slot cell is the same width
regardless of content length, in a container sized `w-fit max-w-full` rather than stretching the
page's full width.

Only M+ shows partial progress toward an unfilled slot (e.g. "6/8" in yellow, `_slot_cell`): Raid
stays a plain "-" until a slot actually unlocks, since which bosses get killed is dictated by the
roster/officers rather than a raider's own choice, so there's nothing meaningful to show short of
the slot unlocking. A World row (`_world_activity_count`/`_world_slot_cells`) sums
`WeeklyVault.world_clears`/`prey_clears`/`weekly_quest_clears` (Delves + Prey Hunts + Weekly
Quests; Zone Events/Assignments have no usable signal) against thresholds `(2, 4, 8)` -- same
shape as M+'s, but an unconfirmed working assumption rather than a documented Blizzard number: as
of 2026-08-07 this whole row rests on the unverified theory that `quests/completed` drops a
weekly-repeatable quest back out at reset, so treat it cautiously until that's confirmed live. An
"Options" row (`_options_cell`) sums how many slots are unlocked in total across Raid, M+ and
World per week, capped at displaying "3+"/green rather than the exact count once met: any 3
unlocked anywhere guarantees the max catch-up currency from a bad vault roll regardless of
category, so distinguishing 3 from 9 isn't useful. The same Options row also carries this
season's Hero/Myth crest totals per week (`_crest_cell`): each week's lifetime "earned" total
(`WeeklyVault.hero_crests_earned`/`myth_crests_earned`) against `shared.vault.crest_target` for
that season week (cumulative weekly cap plus a hardcoded uncapped bonus), green once capped, and
green regardless from the week the season's `Season.crests_uncapped_date` falls in (set in
`/settings/`, see `shared.vault.crests_uncapped`). Not on `/checks/vault/history`, and not yet part
of `meets_requirement`.

Four current-gear lines, all from today's `RaiderCurrentGear` rather than any weekly data
(they're a current gear state, not per-week progress), each green once complete and red
otherwise: a "Venomforged x/5" count under the name (`_venomforged_cell`) of how many
`VENOMFORGED_SLOTS` items have the Venomforged upgrade (out of 4 for a raider with no off hand,
and one fewer per slot holding a `VENOMFORGED_EXEMPT_ITEM_LEVEL`+ item, which outranks a
Venomforged one and can't itself be Venomforged),
and a "Gear" column between the name and the row labels with the Gear tab's upgrades-left and
non-Myth counts (`_upgrade_summaries`, see the Gear tab section below) plus an "x/7 sockets" count
(`_socket_cell`) against `SOCKET_TARGETS` (Fazzbloom's fully-socketed slots), with the short
slots in a hover tooltip. Informational only, not
part of `meets_requirement`. A "Missing Venomforged only" toggle filters on it client-side the same
way "Show missing only" filters on `meets_requirement` (`data-venomforged-done` on each row); with
both on, only raiders missing both stay visible. A raider with no synced gear counts as not done,
so they stay visible under the filter rather than silently dropping out.

Raid and World each default to hidden behind their own "Show Raid"/"Show World" toggle, since M+
is the only metric with a weekly requirement. The table is factored into a macro
(`web/templates/checks/_vault_table.html:render_vault_table`, parameterized on the two toggle
bools) so it renders both as part of the full page and as a standalone fragment; the checkboxes
live in one `data-fetch data-fragment-target="#vault-table-wrapper"` form (`POST
/checks/vault/toggle`) that both submit on `onchange`, always sending both current states together
regardless of which one changed.

Building the toggle as a server re-render (the app's standard fragment-swap pattern) rather than a
client-side CSS show/hide was a deliberate pivot after confirming two real rendering bugs:
`visibility: collapse` on `<col>` doesn't reliably reclaim the column's width in Chrome (it hides
the content but leaves a blank cell-sized gap), and toggling `display: none` on one `<tr>` of a
`rowspan`-spanned pair (the raider-name cell) doesn't reliably shrink that span to the remaining
visible row either -- both leaving the table visibly broken. The name cell's `rowspan` is computed
as `2 + (1 if Raid shown) + (1 if World shown)`, and since the fragment is genuinely freshly
rendered server-side on every toggle (never CSS-hidden), there's no dynamic-hide edge case left to
trip on.

The "Show missing only" filter (`data-meets-requirement` + a `hidden` class, client-only, no
server round trip) defaults *off*, showing every raider; checking it hides any row whose
`meets_requirement` is true. `meets_requirement` (`_meets_vault_requirement`) mirrors the Tuesday
reminder cog's own logic (`bot/cogs/vault_reminders.py:_reminder_message`) exactly, including its
two officer-set `/settings/` overrides -- `Raider.vault_fully_done` always counts as met,
`Raider.vault_mplus_done` swaps the M+-specific bar for the relaxed total-options-across-Raid/M+/
World check (`vault_option_count` >= `OPTIONS_TARGET`) -- so the filter always agrees with who
would actually get pinged, not just the raw M+ bar. It needs its own reapplication after a
Raid/World toggle swap, since `patchFragment` (base.html) replaces `#vault-table-wrapper`
wholesale via `replaceWith` rather than mutating it in place: a `MutationObserver` on the
never-replaced ancestor `#panel-vault` re-runs the filter whenever the wrapper's children change,
catching every swap regardless of which form triggered it.

`/checks/vault/history` is a separate page (linked from the Vault tab, kept distinct since it has
its own season filter and every-synced-week horizontal scroll, where the Vault tab is deliberately
just a fixed 3-week glance) for browsing every synced week at once, newest-first, with the raider
name and Raid/M+ row labels sticky on the left (same click-drag-to-pan interaction as /logs/'s
boss consistency timeline). Unlike the Vault tab it has no Raid/World toggle at all and always
shows every row, since "full history" is meant to be exactly that
(`web/templates/checks/_vault_history_table.html:render_vault_history_table`). Each week's header
shows "Week N" alongside the date (`_vault_history_context`'s `history_week_numbers`): N counts up
from 1 at whichever week is earliest in the currently-selected season's synced `WeeklyVault` data,
with no manual "where did this season start" step needed, and resets automatically at a season
boundary since `weeks` is already scoped to `selected_season`. That table's click-and-drag
horizontal panning script lives inside its own `<script>` regardless, matching the Vault tab's
pattern even though nothing currently forces a fragment-swap re-render of it.

Gear tab
--------
Season-scoped via its own `?gear_season=` param (separate from Kills' `?season=`, resolved from
`RaiderGearSnapshot.season` the same "default to newest" way as `_resolve_vault_season`, see
`_resolve_gear_season`): a week-by-raider table of average equipped item level, bucketed into the
same Wed-6am-London weeks as the Great Vault (`shared/vault.py:current_week_start`, via
`_gear_week_start`, noon-UTC-anchored to dodge any DST/day-boundary edge converting a bare date to
London time).

A "Drilldown" section sits above the table (`_gear_context`, macro
`web/templates/checks/_gear_table.html:render_gear_table`): a hand-rolled SVG line chart
(`#gear-chart`, no charting library, same no-dependency convention as the position-playback and
boss-consistency SVG views) always plots every raider's line, colored by class (`class_colors`,
matching the chip bar/table name colors) rather than a fixed per-slot palette. With ~20-24 raiders
sharing only 13 class colors, a same-class collision is broken by stroke pattern instead of a
further color split (1st raider of a class alphabetically is solid, 2nd dashed, 3rd dotted,
assigned once client-side and independent of selection). Clicking a chip in `#gear-chip-bar` (or
"Select all"/"Clear") "emphasizes" raiders -- full opacity, thicker stroke, end-label, tooltip
inclusion -- versus a dimmed-but-still-class-colored line for everyone else; nothing is emphasized
by default, so the chart opens showing every raider equally. The shared pointermove-driven
crosshair + tooltip lists only emphasized raiders' values at the nearest plotted point (built via
`textContent`/`createElement`, never `innerHTML`, since raider names are user-sourced data as far
as the DOM is concerned), clamped against the chart's own container bounds so it can't render
off-screen near an edge.

The chart alone (not the table below it) also has a client-only Daily toggle switch
(`#gear-granularity-toggle`, same switch styling as the Vault tab's "All raiders"/"Show Raid"/
"Show World" toggles): both bucketings are precomputed
server-side into `gear_chart_json_weekly`/`gear_chart_json_daily` (`_gear_bucket_key`, same
`{weeks, raiders: [{id, name, wow_class, values}]}` shape as each other, daily bucketed by the
snapshot's own date verbatim) and embedded together, so switching is a pure client-side re-render
with no page reload or server round trip -- deliberately, so it doesn't reset chip-emphasized
raiders or scroll position. Daily is more useful early in a season before enough weekly history
exists to average meaningfully; weekly is more useful once a season's daily readings would
otherwise be too noisy to read as a trend. The table stays weekly-only: it's a values-over-time
read the chart already covers at daily resolution when wanted, and a full season of daily columns
would be far wider than the roster-comparison table is meant to be.

Both chart datasets and the class-color map (`class_colors_json`) are embedded via `data-*`
attributes using plain `json.dumps()` in Python, not Jinja's `tojson` filter: `tojson` leaves its
double quotes unescaped for `<script>`-tag use, which breaks out of a quoted HTML attribute the
moment the JSON contains one.

Below the chart, the table (one row per raider, alphabetical, since an ilvl-descending sort only
reads sensibly once several weeks separate raiders) shades each cell on a fixed blue/red diverging
scale (`.gear-cell-*` classes in `checks/index.html`) by a z-score against *that week's* roster
mean/stdev (`_gear_z_tint`) rather than an absolute ilvl gap, so the coloring means the same thing
regardless of how far into a season absolute ilvls have climbed. Each cell's ilvl is formatted to
2 decimal places, since `equipped_item_level` is itself an average of potentially several daily
readings within the week.

Two current-gear columns sit right after each name, "Upgrades left" (missing upgrade steps summed
across every upgradeable item) and "Non-Myth" (items on any track below Myth), decoded from
today's `RaiderCurrentGear.bonus_ids` by `shared/upgrade_tracks.py` (`_upgrade_summaries`), with
crafted items excluded from both. They only appear when the selected season is the live one
(`gear_show_upgrades`), since they describe gear as of the last sync rather than any week in the
table, and would be misleading next to a past season's history.
"""

import datetime
import json

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from shared.app_settings import get_app_settings
from shared.models import (
    Boss,
    Mount,
    MountStatus,
    Raider,
    RaiderCurrentGear,
    RaiderGearSnapshot,
    Season,
    Tier,
    WeeklyVault,
)
from shared.season_resolution import current_season
from shared.upgrade_tracks import upgrade_summary
from shared.vault import (
    HERO_CREST_UNCAPPED_BONUS,
    MPLUS_REQUIREMENT_LEVEL,
    MPLUS_SLOT_THRESHOLDS,
    MYTH_CREST_UNCAPPED_BONUS,
    OPTIONS_TARGET,
    RAID_SLOT_THRESHOLDS,
    WORLD_SLOT_THRESHOLDS,
    crest_target,
    crests_uncapped,
    current_week_start,
    meets_mplus_requirement,
    ranked_mplus_row,
    season_week_number,
    vault_option_count,
    world_activity_count,
)
from web.deps import get_session, require_officer
from web.season import resolve_season

# Mirrors base.html's `class_colors` Jinja global: duplicated here (not imported from a shared
# source) because that dict only exists as a Jinja template global, and this is the one spot in
# Python that needs it to render the vault table fragment outside a full page render (see
# vault_toggle/vault_history_toggle below), same reasoning as web/routers/settings.py:CLASS_COLORS.
CLASS_COLORS = {
    "Warrior": "#C79C6E",
    "Paladin": "#F58CBA",
    "Hunter": "#ABD473",
    "Rogue": "#FFF569",
    "Priest": "#FFFFFF",
    "Death Knight": "#C41E3A",
    "Shaman": "#0070DE",
    "Mage": "#69CCF0",
    "Warlock": "#9482C9",
    "Monk": "#00FF96",
    "Druid": "#FF7D0A",
    "Demon Hunter": "#A330C9",
    "Evoker": "#33937F",
}

# Real vault mechanics: N distinct bosses killed / M+ dungeons run this week unlocks each of the
# 3 reward slots, valued at the highest difficulty/keystone level among the kills/runs counted
# toward that slot. Thresholds live in shared/vault.py, shared with the reminder cog.
_RAID_SLOT_THRESHOLDS = RAID_SLOT_THRESHOLDS
_MPLUS_SLOT_THRESHOLDS = MPLUS_SLOT_THRESHOLDS
_DIFFICULTY_RANK = {"LFR": 0, "NORMAL": 1, "HEROIC": 2, "MYTHIC": 3}
# Raid slots aren't checked against a requirement: which bosses get killed is dictated by the
# roster/officers, not a raider's own choice, so there's nothing to hold an individual to there.

# RaiderCurrentGear slots that can take the Venomforged upgrade.
VENOMFORGED_SLOTS = ("neck", "trinket1", "trinket2", "main_hand", "off_hand")
# An item at or above this item level is already higher than any Venomforged item and can't be
# Venomforged itself, so its slot drops out of the Venomforged count. Bump each season.
VENOMFORGED_EXEMPT_ITEM_LEVEL = 344

# RaiderCurrentGear slot -> sockets every raider is expected to have there, matching Fazzbloom's
# fully-socketed gear as of 2026-11-09 (live Blizzard equipment call). Bump if a new season adds
# socket sources.
SOCKET_TARGETS = {
    "head": 1,
    "neck": 2,
    "wrist": 1,
    "waist": 1,
    "finger1": 1,
    "finger2": 1,
}

# RaiderCurrentGear slot slug -> display name, in paperdoll order (the non-Myth tooltip's order).
_SLOT_LABELS = {
    "head": "Head",
    "neck": "Neck",
    "shoulder": "Shoulder",
    "back": "Back",
    "chest": "Chest",
    "wrist": "Wrist",
    "hands": "Hands",
    "waist": "Waist",
    "legs": "Legs",
    "feet": "Feet",
    "finger1": "Ring 1",
    "finger2": "Ring 2",
    "trinket1": "Trinket 1",
    "trinket2": "Trinket 2",
    "main_hand": "Main Hand",
    "off_hand": "Off Hand",
}
_SLOT_ORDER = {slot: i for i, slot in enumerate(_SLOT_LABELS)}

router = APIRouter(prefix="/checks", dependencies=[Depends(require_officer)])
templates = Jinja2Templates(directory="web/templates")


async def _kills_context(
    session: AsyncSession, expansion: str | None, season: str | None
) -> dict:
    all_seasons, season = await resolve_season(session, expansion, season)
    if season is None:
        return {
            "tiers": [],
            "all_seasons": [],
            "current_season": None,
            "boss_data": {},
        }

    tiers = list(
        await session.scalars(
            select(Tier)
            .where(Tier.season_id == season.id)
            .options(
                selectinload(Tier.bosses).selectinload(Boss.raider_kills),
                selectinload(Tier.expansion),
            )
            .order_by(Tier.order, Tier.name)
        )
    )

    raiders = list(
        await session.scalars(
            select(Raider)
            .where(Raider.is_active == True)  # noqa: E712
            .order_by(Raider.character_name)
        )
    )

    boss_data: dict[int, dict] = {}
    for tier in tiers:
        for boss in tier.bosses:
            killed_ids = {rk.raider_id for rk in boss.raider_kills}
            boss_data[boss.id] = {
                "killed": [r for r in raiders if r.id in killed_ids],
                "not_killed": [r for r in raiders if r.id not in killed_ids],
            }

    return {
        "tiers": tiers,
        "all_seasons": all_seasons,
        "current_season": season,
        "boss_data": boss_data,
    }


async def _mounts_context(session: AsyncSession) -> dict:
    mounts = list(
        await session.scalars(
            select(Mount)
            .options(
                selectinload(Mount.raider_statuses).selectinload(MountStatus.raider)
            )
            .order_by(Mount.order.desc(), Mount.name)
        )
    )
    # A raider deactivated (e.g. dropped from wowaudit's tracked roster) keeps their historical
    # MountStatus rows rather than having them deleted, but the tracker should stop showing them
    # as still wanting/having a mount: same reasoning as kills' boss_data, which only ever
    # builds its killed/not_killed lists from the active raiders list.
    for mount in mounts:
        mount.active_statuses = [s for s in mount.raider_statuses if s.raider.is_active]

    raiders = list(
        await session.scalars(
            select(Raider)
            .where(Raider.is_active == True)  # noqa: E712
            .order_by(Raider.character_name)
        )
    )
    return {"mounts": mounts, "raiders": raiders}


def _slot_cell(count: int, threshold: int, filled_text: str) -> dict:
    """One vault slot's cell: `filled_text` (e.g. "Heroic"/"+10") once `count` has reached
    `threshold`, a progress fraction (e.g. "4/6") once there's some progress but the slot isn't
    unlocked yet, or "-" with no progress at all.
    """
    if count >= threshold:
        return {"text": filled_text, "filled": True}
    if count:
        return {"text": f"{count}/{threshold}", "filled": False}
    return {"text": "-", "filled": False}


def _raid_slot_cells(raid_kills: list[dict]) -> list[dict]:
    # No partial-progress fraction here (unlike M+ below): which bosses get killed is dictated
    # by the roster/officers, not a raider's own choice, so there's nothing meaningful to show
    # short of the slot actually unlocking.
    ranked = sorted(
        raid_kills,
        key=lambda k: _DIFFICULTY_RANK.get(k["difficulty"], -1),
        reverse=True,
    )
    return [
        {"text": ranked[threshold - 1]["difficulty"].title(), "filled": True}
        if len(ranked) >= threshold
        else {"text": "-", "filled": False}
        for threshold in _RAID_SLOT_THRESHOLDS
    ]


def _mplus_slot_cell_text(entry: dict) -> str:
    if entry["kind"] == "keystone":
        return f"+{entry['keystone_level']}"
    return entry["difficulty"].title()


def _mplus_slot_cells(mplus_runs: list[dict], dungeon_clears: list[dict]) -> list[dict]:
    ranked = ranked_mplus_row(mplus_runs, dungeon_clears)
    cells = []
    for threshold in _MPLUS_SLOT_THRESHOLDS:
        filled_entry = ranked[threshold - 1] if len(ranked) >= threshold else None
        cell = _slot_cell(
            len(ranked),
            threshold,
            _mplus_slot_cell_text(filled_entry) if filled_entry else "",
        )
        # Green rather than the usual plain-white "filled" text once the slot's actual run is a
        # real +10-or-above keystone, i.e. it clears MPLUS_REQUIREMENT_LEVEL, the same bar
        # meets_mplus_requirement checks against -- a non-keystone dungeon clear or a keystone
        # below +10 fills the slot count-wise but never earns this highlight.
        cell["meets_level"] = bool(
            filled_entry
            and filled_entry["kind"] == "keystone"
            and filled_entry["keystone_level"] >= MPLUS_REQUIREMENT_LEVEL
        )
        cells.append(cell)
    return cells


# Thresholds/counting logic live in shared/vault.py, shared with the reminder cog.
_WORLD_SLOT_THRESHOLDS = WORLD_SLOT_THRESHOLDS
_world_activity_count = world_activity_count


def _world_slot_cells(count: int) -> list[dict]:
    # No item-quality gradient to show once filled (unlike Raid's difficulty/M+'s keystone
    # level): every World activity source counts equally, so a filled slot just shows its own
    # threshold (e.g. "2", "4") rather than the raw total, which would otherwise show the same
    # number 2-3 times over (a raider with 5 activities reads "5 5 5/8" instead of "2 4 5/8").
    return [
        _slot_cell(count, threshold, str(threshold))
        for threshold in _WORLD_SLOT_THRESHOLDS
    ]


_OPTIONS_TARGET = OPTIONS_TARGET


def _options_cell(*slot_cell_groups: list[dict]) -> dict:
    filled = sum(1 for group in slot_cell_groups for cell in group if cell["filled"])
    if filled >= _OPTIONS_TARGET:
        return {"text": f"{_OPTIONS_TARGET}+", "filled": True}
    return {"text": str(filled), "filled": False}


def _crest_cell(
    earned: int | None,
    season_week: int | None,
    uncapped_bonus: int,
    uncapped: bool = False,
) -> dict:
    """One crest tier's cell: `earned` lifetime crests against the cumulative target for
    `season_week`. `known` is False (rendered as a muted "-") when there's no synced total for
    that week, or no season week to compute a target from. An `uncapped` week (see
    `shared.vault.crests_uncapped`) has no target left to miss, so any synced total is capped.
    """
    if earned is not None and uncapped:
        return {"text": str(earned), "known": True, "capped": True}
    if earned is None or season_week is None:
        return {"text": "-", "known": False, "capped": False}
    target = crest_target(season_week, uncapped_bonus)
    capped = earned >= target
    # The target is only worth showing while there's still a gap to close.
    return {
        "text": str(earned) if capped else f"{earned}/{target}",
        "known": True,
        "capped": capped,
    }


def _crest_cells(
    vault: WeeklyVault | None, season_week: int | None, uncapped: bool = False
) -> dict:
    return {
        "myth": _crest_cell(
            vault.myth_crests_earned if vault else None,
            season_week,
            MYTH_CREST_UNCAPPED_BONUS,
            uncapped,
        ),
        "hero": _crest_cell(
            vault.hero_crests_earned if vault else None,
            season_week,
            HERO_CREST_UNCAPPED_BONUS,
            uncapped,
        ),
    }


def _season_week_numbers(
    weeks: list[datetime.date], first_week: datetime.date | None, season: Season | None
) -> dict[datetime.date, int]:
    """Season week number per week (see `shared.vault.season_week_number`). Empty when there's
    no synced data yet.
    """
    if first_week is None:
        return {}
    return {
        week: number
        for week in weeks
        if (number := season_week_number(week, first_week, season)) is not None
    }


def _meets_vault_requirement(
    raider: Raider, vault: WeeklyVault | None, mplus_slots_required: int
) -> bool:
    """Whether this raider is "done" for the week -- i.e. the Tuesday reminder cog
    (bot/cogs/vault_reminders.py:_reminder_message) would send them nothing -- for the Vault tab's
    "Show missing only" filter (web/templates/checks/index.html). Mirrors that function's checks
    exactly, including the two officer-set /settings/ overrides (`vault_fully_done`,
    `vault_mplus_done`), so the filter always agrees with who actually gets pinged.
    """
    if raider.vault_fully_done:
        return True
    if vault is None:
        return False
    if raider.vault_mplus_done:
        return vault_option_count(vault) >= OPTIONS_TARGET
    return meets_mplus_requirement(
        vault.mplus_runs or [], vault.dungeon_clears or [], mplus_slots_required
    )


def _venomforged_cell(gear_rows: list[RaiderCurrentGear]) -> dict | None:
    """Venomforged progress across whichever VENOMFORGED_SLOTS this raider has equipped, so a
    raider with no off hand (two-hander) is out of 4 rather than 5. A slot holding a
    VENOMFORGED_EXEMPT_ITEM_LEVEL+ item is left out of the total too, since there's nothing to
    upgrade there. None when none of those slots are synced at all, so the Vault tab shows nothing
    rather than a misleading "0/0".
    """
    slotted = [row for row in gear_rows if row.slot in VENOMFORGED_SLOTS]
    if not slotted:
        return None
    countable = [
        row
        for row in slotted
        if row.item_level is None or row.item_level < VENOMFORGED_EXEMPT_ITEM_LEVEL
    ]
    done = sum(1 for row in countable if row.venomforged)
    return {"done": done, "total": len(countable)}


def _socket_cell(gear_rows: list[RaiderCurrentGear]) -> dict | None:
    """Sockets across SOCKET_TARGETS' slots, out of the target total, each slot capped at its
    target so a spare socket elsewhere can't hide a missing one. An unsynced slot counts as 0
    sockets. `missing` names the short slots ("Head, Neck") for the hover tooltip. None until at
    least one target slot has a synced `socket_count`, so rows synced before that column existed
    show nothing rather than a misleading "0/7".
    """
    counts = {
        row.slot: row.socket_count
        for row in gear_rows
        if row.slot in SOCKET_TARGETS and row.socket_count is not None
    }
    if not counts:
        return None
    done = 0
    missing = []
    for slot, target in SOCKET_TARGETS.items():
        have = min(counts.get(slot, 0), target)
        done += have
        if have < target:
            missing.append(_SLOT_LABELS[slot])
    return {
        "done": done,
        "total": sum(SOCKET_TARGETS.values()),
        "missing": ", ".join(missing),
    }


async def _current_gear_cells(
    session: AsyncSession, raider_ids: list[int]
) -> tuple[dict[int, dict | None], dict[int, dict | None]]:
    """Per raider: (_venomforged_cell, _socket_cell), off one RaiderCurrentGear query."""
    rows_by_raider: dict[int, list[RaiderCurrentGear]] = {rid: [] for rid in raider_ids}
    for row in await session.scalars(
        select(RaiderCurrentGear).where(
            RaiderCurrentGear.raider_id.in_(raider_ids),
            RaiderCurrentGear.slot.in_({*VENOMFORGED_SLOTS, *SOCKET_TARGETS}),
        )
    ):
        rows_by_raider[row.raider_id].append(row)
    venomforged = {rid: _venomforged_cell(rows) for rid, rows in rows_by_raider.items()}
    sockets = {rid: _socket_cell(rows) for rid, rows in rows_by_raider.items()}
    return venomforged, sockets


def _active_raiders(session: AsyncSession):
    return session.scalars(
        select(Raider)
        .where(Raider.is_active == True)  # noqa: E712
        .order_by(Raider.character_name)
    )


async def _vault_context(session: AsyncSession) -> dict:
    app_settings = await get_app_settings(session)
    mplus_slots_required = app_settings.vault_mplus_slots_required
    this_week = current_week_start()
    prev_week = this_week - datetime.timedelta(days=7)
    prev2_week = this_week - datetime.timedelta(days=14)
    weeks = [this_week, prev_week, prev2_week]

    season = await current_season(session)
    first_season_week = (
        await session.scalar(
            select(func.min(WeeklyVault.week_start)).where(
                WeeklyVault.season_id == season.id
            )
        )
        if season is not None
        else None
    )
    season_weeks = _season_week_numbers(weeks, first_season_week, season)
    uncapped_weeks = [crests_uncapped(week, season) for week in weeks]

    raiders = list(await _active_raiders(session))
    vaults_by_raider_week = {
        (v.raider_id, v.week_start): v
        for v in await session.scalars(
            select(WeeklyVault).where(WeeklyVault.week_start.in_(weeks))
        )
    }
    venomforged_by_raider, sockets_by_raider = await _current_gear_cells(
        session, [r.id for r in raiders]
    )
    upgrades_by_raider = await _upgrade_summaries(session, [r.id for r in raiders])

    rows = []
    for raider in raiders:
        vaults = [vaults_by_raider_week.get((raider.id, week)) for week in weeks]
        raid_cells = [_raid_slot_cells(v.raid_kills or [] if v else []) for v in vaults]
        mplus_cells = [
            _mplus_slot_cells(
                v.mplus_runs or [] if v else [], v.dungeon_clears or [] if v else []
            )
            for v in vaults
        ]
        world_cells = [_world_slot_cells(_world_activity_count(v)) for v in vaults]
        current = vaults[0]
        venomforged = venomforged_by_raider[raider.id]
        rows.append(
            {
                "raider": raider,
                "venomforged": venomforged,
                "venomforged_done": venomforged is not None
                and venomforged["done"] == venomforged["total"],
                "sockets": sockets_by_raider[raider.id],
                "upgrades": upgrades_by_raider.get(raider.id),
                "current_raid": raid_cells[0],
                "current_mplus": mplus_cells[0],
                "current_world": world_cells[0],
                "previous_raid": raid_cells[1],
                "previous_mplus": mplus_cells[1],
                "previous_world": world_cells[1],
                "prev2_raid": raid_cells[2],
                "prev2_mplus": mplus_cells[2],
                "prev2_world": world_cells[2],
                "current_options": _options_cell(
                    raid_cells[0], mplus_cells[0], world_cells[0]
                ),
                "previous_options": _options_cell(
                    raid_cells[1], mplus_cells[1], world_cells[1]
                ),
                "prev2_options": _options_cell(
                    raid_cells[2], mplus_cells[2], world_cells[2]
                ),
                "current_crests": _crest_cells(
                    vaults[0], season_weeks.get(weeks[0]), uncapped_weeks[0]
                ),
                "previous_crests": _crest_cells(
                    vaults[1], season_weeks.get(weeks[1]), uncapped_weeks[1]
                ),
                "prev2_crests": _crest_cells(
                    vaults[2], season_weeks.get(weeks[2]), uncapped_weeks[2]
                ),
                "meets_requirement": _meets_vault_requirement(
                    raider, current, mplus_slots_required
                ),
            }
        )

    return {
        "vault_rows": rows,
        "vault_current_week": this_week,
        "vault_prev_week": prev_week,
        "vault_prev2_week": prev2_week,
    }


async def _resolve_vault_season(
    session: AsyncSession,
    requested_expansion_slug: str | None,
    requested_season_slug: str | None,
) -> tuple[list[Season], Season | None]:
    """Same "default to newest" idiom as web/season.py:resolve_season, sourced from
    `WeeklyVault.season_id` (stamped at sync time) rather than `Tier.season_id` directly, since a
    season with configured tiers but no vault data synced yet shouldn't show as a selectable,
    empty option here.
    """
    all_seasons = list(
        await session.scalars(
            select(Season)
            .join(WeeklyVault, WeeklyVault.season_id == Season.id)
            .distinct()
            .order_by(Season.name)
            .options(selectinload(Season.expansion))
        )
    )
    if not all_seasons:
        return [], None
    season = None
    if requested_expansion_slug is not None and requested_season_slug is not None:
        season = next(
            (
                s
                for s in all_seasons
                if s.expansion.slug == requested_expansion_slug
                and s.slug == requested_season_slug
            ),
            None,
        )
    if season is None:
        season = all_seasons[-1]
    return all_seasons, season


async def _vault_history_context(
    session: AsyncSession, expansion: str | None, season: str | None
) -> dict:
    all_seasons, selected_season = await _resolve_vault_season(
        session, expansion, season
    )

    # Newest first: an officer opening this page cares about recent weeks, and the sticky
    # raider/metric columns sit at the scroll container's left edge, so newest-first keeps the
    # most relevant data nearest to what's already anchored on screen.
    weeks_query = select(WeeklyVault.week_start).distinct()
    if selected_season is not None:
        weeks_query = weeks_query.where(WeeklyVault.season_id == selected_season.id)
    weeks = list(
        await session.scalars(weeks_query.order_by(WeeklyVault.week_start.desc()))
    )

    raiders = list(await _active_raiders(session))
    vaults_query = select(WeeklyVault)
    if selected_season is not None:
        vaults_query = vaults_query.where(WeeklyVault.season_id == selected_season.id)
    vaults_by_raider_week = {
        (v.raider_id, v.week_start): v for v in await session.scalars(vaults_query)
    }

    rows = []
    for raider in raiders:
        raid_week_cells = []
        mplus_week_cells = []
        world_week_cells = []
        options_week_cells = []
        for week in weeks:
            vault = vaults_by_raider_week.get((raider.id, week))
            raid_cells = _raid_slot_cells(vault.raid_kills or [] if vault else [])
            mplus_cells = _mplus_slot_cells(
                vault.mplus_runs or [] if vault else [],
                vault.dungeon_clears or [] if vault else [],
            )
            world_cells = _world_slot_cells(_world_activity_count(vault))
            raid_week_cells.append(raid_cells)
            mplus_week_cells.append(mplus_cells)
            world_week_cells.append(world_cells)
            options_week_cells.append(
                _options_cell(raid_cells, mplus_cells, world_cells)
            )
        rows.append(
            {
                "raider": raider,
                "raid_week_cells": raid_week_cells,
                "mplus_week_cells": mplus_week_cells,
                "world_week_cells": world_week_cells,
                "options_week_cells": options_week_cells,
            }
        )

    # `weeks` is already scoped to `selected_season`, so week numbering resets automatically at
    # a season boundary.
    return {
        "history_weeks": weeks,
        "history_week_numbers": _season_week_numbers(
            weeks, min(weeks) if weeks else None, selected_season
        ),
        "history_rows": rows,
        "history_all_seasons": all_seasons,
        "history_selected_season": selected_season,
    }


# ── Gear ──────────────────────────────────────────────────────────────────────

# z-score bands for a raider-week's average item level vs that week's roster mean: how far
# above/below "typical for the roster that week" a cell is, not an absolute ilvl gap, so the
# table reads the same regardless of how far into a season (and how high absolute ilvls run).
_GEAR_MILD_Z = 0.5
_GEAR_STRONG_Z = 1.5


async def _resolve_gear_season(
    session: AsyncSession,
    requested_expansion_slug: str | None,
    requested_season_slug: str | None,
) -> tuple[list[Season], Season | None]:
    """Same "default to newest" idiom as _resolve_vault_season, sourced from
    RaiderGearSnapshot.season_id (stamped at sync time) rather than Tier.season_id directly,
    since a season with configured tiers but no gear snapshots synced yet shouldn't be
    selectable here.
    """
    all_seasons = list(
        await session.scalars(
            select(Season)
            .join(RaiderGearSnapshot, RaiderGearSnapshot.season_id == Season.id)
            .distinct()
            .order_by(Season.name)
            .options(selectinload(Season.expansion))
        )
    )
    if not all_seasons:
        return [], None
    season = None
    if requested_expansion_slug is not None and requested_season_slug is not None:
        season = next(
            (
                s
                for s in all_seasons
                if s.expansion.slug == requested_expansion_slug
                and s.slug == requested_season_slug
            ),
            None,
        )
    if season is None:
        season = all_seasons[-1]
    return all_seasons, season


def _gear_week_start(snapshot_date: datetime.date) -> datetime.date:
    """Buckets a plain UTC calendar date (RaiderGearSnapshot.date) into its Great Vault week
    (Wed 6am London, shared/vault.py:current_week_start): noon UTC avoids any DST/day-boundary
    surprise when converting to London time for a date with no time-of-day of its own.
    """
    return current_week_start(
        datetime.datetime.combine(
            snapshot_date, datetime.time(12, 0), tzinfo=datetime.timezone.utc
        )
    )


def _gear_bucket_key(snapshot_date: datetime.date, granularity: str) -> datetime.date:
    """The date each RaiderGearSnapshot is grouped under: the snapshot's own date verbatim in
    "daily" granularity (useful early in a season, before there's enough history for weekly
    averages to mean much), or its Great Vault week start in "weekly" (useful later, once daily
    noise would otherwise make the trend line hard to read). Both plotted-point counts still
    average over however many raw readings share a bucket -- daily buckets just usually hold one.
    """
    if granularity == "daily":
        return snapshot_date
    return _gear_week_start(snapshot_date)


def _gear_chart_data(
    snapshots: list[RaiderGearSnapshot], raiders: list[Raider], granularity: str
) -> dict:
    """One `{weeks, raiders: [{id, name, wow_class, values}]}` blob for the drilldown chart at a
    given granularity -- called twice (once per granularity) so both are ready client-side for
    the chart's own no-reload Weekly/Daily toggle (see this module's docstring). Raider order is
    alphabetical, matching the table's row order for whichever raider actually has a reading.
    """
    buckets: dict[int, dict[datetime.date, list[int]]] = {}
    for snap in snapshots:
        bucket = _gear_bucket_key(snap.date, granularity)
        buckets.setdefault(snap.raider_id, {}).setdefault(bucket, []).append(
            snap.equipped_item_level
        )
    period_avg = {
        raider_id: {
            period: sum(vals) / len(vals) for period, vals in per_period.items()
        }
        for raider_id, per_period in buckets.items()
    }
    periods = sorted({p for per_raider in period_avg.values() for p in per_raider})

    ordered_raiders = sorted(
        (r for r in raiders if period_avg.get(r.id)),
        key=lambda r: r.character_name.lower(),
    )
    return {
        "weeks": [p.isoformat() for p in periods],
        "raiders": [
            {
                "id": raider.id,
                "name": raider.character_name,
                "wow_class": raider.wow_class,
                "values": [period_avg.get(raider.id, {}).get(p) for p in periods],
            }
            for raider in ordered_raiders
        ],
    }


def _gear_z_tint(z: float) -> str:
    if z >= _GEAR_STRONG_Z:
        return "above-strong"
    if z >= _GEAR_MILD_Z:
        return "above-mild"
    if z <= -_GEAR_STRONG_Z:
        return "below-strong"
    if z <= -_GEAR_MILD_Z:
        return "below-mild"
    return "neutral"


def _upgrade_cell(items: list[tuple[str, list[int] | None]]) -> dict:
    """`shared.upgrade_tracks.upgrade_summary` shaped for display: `non_myth` as a count, plus
    `non_myth_title` naming each of those slots and its track, one per line (e.g. "Hands
    (Hero)\\nRing 2 (Hero)"), for the count's hover tooltip (`data-tip`, see checks/index.html),
    in paperdoll order.
    """
    ordered = sorted(items, key=lambda item: _SLOT_ORDER.get(item[0], len(_SLOT_ORDER)))
    summary = upgrade_summary(ordered)
    return {
        "upgrades_left": summary["upgrades_left"],
        "non_myth": len(summary["non_myth"]),
        "non_myth_title": "\n".join(
            f"{_SLOT_LABELS.get(slot, slot)} ({track})"
            for slot, track in summary["non_myth"]
        ),
    }


async def _upgrade_summaries(
    session: AsyncSession, raider_ids: list[int]
) -> dict[int, dict]:
    """raider_id -> `_upgrade_cell` of their current gear; a raider with no synced
    RaiderCurrentGear rows is simply absent (rendered as "-").
    """
    items_by_raider: dict[int, list[tuple[str, list[int] | None]]] = {}
    for row in await session.scalars(
        select(RaiderCurrentGear).where(RaiderCurrentGear.raider_id.in_(raider_ids))
    ):
        items_by_raider.setdefault(row.raider_id, []).append((row.slot, row.bonus_ids))
    return {rid: _upgrade_cell(items) for rid, items in items_by_raider.items()}


async def _gear_context(
    session: AsyncSession, gear_expansion: str | None, gear_season: str | None
) -> dict:
    all_seasons, selected_season = await _resolve_gear_season(
        session, gear_expansion, gear_season
    )
    empty = {
        "gear_all_seasons": all_seasons,
        "gear_selected_season": selected_season,
        "gear_weeks": [],
        "gear_rows": [],
        "gear_show_upgrades": False,
        "gear_chart_json_weekly": "{}",
        "gear_chart_json_daily": "{}",
    }
    if selected_season is None:
        return empty

    raiders = list(await _active_raiders(session))
    if not raiders:
        return empty

    snapshots = list(
        await session.scalars(
            select(RaiderGearSnapshot).where(
                RaiderGearSnapshot.season_id == selected_season.id,
                RaiderGearSnapshot.raider_id.in_([r.id for r in raiders]),
            )
        )
    )
    if not snapshots:
        return empty

    # raider_id -> week -> [ilvl, ilvl, ...] (usually one reading, more if refreshed mid-week)
    buckets: dict[int, dict[datetime.date, list[int]]] = {}
    for snap in snapshots:
        week = _gear_week_start(snap.date)
        buckets.setdefault(snap.raider_id, {}).setdefault(week, []).append(
            snap.equipped_item_level
        )

    # raider_id -> week -> average ilvl that week
    weekly_avg = {
        raider_id: {week: sum(vals) / len(vals) for week, vals in per_week.items()}
        for raider_id, per_week in buckets.items()
    }
    weeks = sorted({week for per_raider in weekly_avg.values() for week in per_raider})

    # week -> (mean, stdev) across raiders with a reading that week: the z-score baseline
    week_stats: dict[datetime.date, tuple[float, float]] = {}
    for week in weeks:
        values = [
            weekly_avg[r.id][week] for r in raiders if week in weekly_avg.get(r.id, {})
        ]
        mean = sum(values) / len(values)
        variance = sum((v - mean) ** 2 for v in values) / len(values)
        week_stats[week] = (mean, variance**0.5)

    rows = []
    for raider in raiders:
        raider_weekly = weekly_avg.get(raider.id)
        if not raider_weekly:
            continue
        cells = []
        for week in weeks:
            if week not in raider_weekly:
                cells.append(None)
                continue
            avg = raider_weekly[week]
            mean, stdev = week_stats[week]
            z = (avg - mean) / stdev if stdev else 0.0
            cells.append({"ilvl": f"{avg:.2f}", "tint": _gear_z_tint(z)})
        rows.append({"raider": raider, "cells": cells})

    # Alphabetical by name: an ilvl-descending sort only reads sensibly once several weeks of
    # history exist to separate raiders; with only a week or two of data most rows tie, so the
    # order looks arbitrary rather than meaningful.
    rows.sort(key=lambda row: row["raider"].character_name.lower())

    live_season = await current_season(session)
    show_upgrades = live_season is not None and live_season.id == selected_season.id
    if show_upgrades:
        summaries = await _upgrade_summaries(session, [r.id for r in raiders])
        for row in rows:
            row["upgrades"] = summaries.get(row["raider"].id)

    return {
        "gear_all_seasons": all_seasons,
        "gear_selected_season": selected_season,
        "gear_weeks": weeks,
        "gear_rows": rows,
        "gear_show_upgrades": show_upgrades,
        "gear_chart_json_weekly": json.dumps(
            _gear_chart_data(snapshots, raiders, "weekly")
        ),
        "gear_chart_json_daily": json.dumps(
            _gear_chart_data(snapshots, raiders, "daily")
        ),
    }


@router.get("/", response_class=HTMLResponse)
async def checks_index(
    request: Request,
    expansion: str | None = None,
    season: str | None = None,
    gear_expansion: str | None = None,
    gear_season: str | None = None,
    show_raid: bool = False,
    show_world: bool = False,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    app_settings = await get_app_settings(session)
    context = {
        "request": request,
        "user": user,
        "vault_show_raid": show_raid,
        "vault_show_world": show_world,
        "checks_synced_at": app_settings.checks_synced_at,
        # json.dumps, not the `tojson` Jinja filter: `tojson` is meant for embedding inside a
        # <script> tag and leaves its double quotes unescaped, which breaks out of an HTML
        # attribute the moment the JSON contains one (every key/value does). Plain json.dumps
        # goes through normal Jinja autoescaping instead, same as gear_chart_json below.
        "class_colors_json": json.dumps(CLASS_COLORS),
        "venomforged_exempt_item_level": VENOMFORGED_EXEMPT_ITEM_LEVEL,
    }
    context.update(await _kills_context(session, expansion, season))
    context.update(await _mounts_context(session))
    context.update(await _vault_context(session))
    context.update(await _gear_context(session, gear_expansion, gear_season))
    return templates.TemplateResponse("checks/index.html", context)


@router.post("/vault/toggle", response_model=None)
async def vault_toggle(
    show_raid: bool = Form(False),
    show_world: bool = Form(False),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> JSONResponse:
    """Re-renders the Vault tab's table fragment for a new Raid/World toggle state: see
    web/templates/checks/_vault_table.html's `render_vault_table` macro. Backs the "Show Raid"/
    "Show World" form on `/checks/`'s Vault tab (data-fragment-target="#vault-table-wrapper");
    both checkboxes submit together in one request regardless of which one changed, so this
    always receives the full current toggle state rather than a single flag to flip.
    """
    context = await _vault_context(session)
    html = templates.get_template("checks/_vault_table.html").module.render_vault_table(
        context["vault_rows"],
        context["vault_current_week"],
        context["vault_prev_week"],
        context["vault_prev2_week"],
        show_raid,
        show_world,
        CLASS_COLORS,
    )
    return JSONResponse({"html": html})


@router.get("/vault/history", response_class=HTMLResponse)
async def vault_history(
    request: Request,
    expansion: str | None = None,
    season: str | None = None,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    context = {"request": request, "user": user}
    context.update(await _vault_history_context(session, expansion, season))
    return templates.TemplateResponse("checks/vault_history.html", context)


async def _set_wants(
    session: AsyncSession, mount_id: int, raider_id: int, wants: bool
) -> None:
    status = await session.scalar(
        select(MountStatus).where(
            MountStatus.mount_id == mount_id,
            MountStatus.raider_id == raider_id,
        )
    )
    if status is None:
        session.add(
            MountStatus(mount_id=mount_id, raider_id=raider_id, wants_mount=wants)
        )
    elif not status.has_mount:
        status.wants_mount = wants
    await session.commit()


@router.post("/mounts/{mount_id}/want/{raider_id}")
async def set_want(
    mount_id: int,
    raider_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    await _set_wants(session, mount_id, raider_id, wants=True)
    return RedirectResponse("/checks/", status_code=303)


@router.post("/mounts/{mount_id}/pass/{raider_id}")
async def set_pass(
    mount_id: int,
    raider_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    await _set_wants(session, mount_id, raider_id, wants=False)
    return RedirectResponse("/checks/", status_code=303)


@router.post("/mounts/{mount_id}/add-raider")
async def add_raider_to_mount(
    mount_id: int,
    raider_id: int = Form(...),
    wants: str = Form("want"),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    await _set_wants(session, mount_id, raider_id, wants=(wants == "want"))
    return RedirectResponse("/checks/", status_code=303)
