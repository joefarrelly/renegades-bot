"""/logs/ -- Warcraft Logs pull review, open to any officer (router-level `require_officer`).
Importing and deleting a report stay `require_super_admin`.

Navigation is list of ingested reports (title, zone, owner, date) -> pulls-as-cards within a
report (kill/wipe badge, wipe % via `Fight.fight_percentage`) -> per-pull review page, tabbed
Summary/Details/Player/Buffs/Positions (Summary is the default tab on opening a pull).

Pull numbers shown in both the report's pull-card grid and the per-pull page header
(`_boss_pull_numbers`) are scoped per boss+difficulty (Pull 1/2 on one boss, then Pull 1 again on
the next), not `Fight.pull_number` itself, which counts every pull in the report regardless of
boss and still backs the actual `/logs/<report_id>/fights/<pull_number>` routing/ordering. The
per-pull header also has Prev/Next pull buttons stepping through `Fight.pull_number` (the whole
report's pull order, not scoped to one boss), disabled at pull 1 or the report's latest pull:
`fight_detail`/`latest_pull` compute `prev_pull_number`/`next_pull_number` from `pull_number` and
`latest_pull_number` directly, relying on pull numbers staying contiguous per report (see the
reclassified-fight renumbering in bot/cogs/logs.py) rather than querying for neighbouring rows.
The header additionally shows combat duration, wipe % (on a wipe), and the deepest phase reached
(no separate elapsed time: combat duration already covers that), live-fetched per page view from
WCL (`_fight_phase_transitions`, using `bot.wcl_client.fetch_fight_phase_data`) rather than
cached, since phase reach is only useful for the specific pull being viewed -- same rationale as
`BossPositionWindow`'s live phase resolution.

Any ability name shown anywhere on this page (Summary/Details/Player/Avoidable) is overridden by
`AbilityDisplayName` when one exists for that spell id on this boss: applied once, inside the
`ability_link` macro itself (keyed by ability id, which is a real Wowhead spell id, so it can't
collide with an unrelated ability elsewhere on the page), so every call site gets it for free. The
Wowhead-linked icon/name still points at the real spell page, so hovering shows WCL's actual name
via the Wowhead tooltip widget regardless of the display override. boss-consistency's ability names
come from `TrackedAbility`, a different model entirely, and aren't affected.

Summary tab
-----------
The first 6 deaths this pull, in order, each showing the class-colored player name, the killing
ability and the time of death. A death actually caused by Twin Fangs' Group Soak (a second hit)
additionally carries which wave killed them and who else soaked that wave alongside them, from
`group_soak_death_context()`, surfaced next to that player's death entry wherever deaths are shown
(Summary/Details/Player tabs) -- kept here rather than moved to the Mechanics tab below, since it's
about how that specific death happened, not the mechanic itself. Eternal Venom tick/stack-cap
deaths are similarly relabeled in place via `venom_death_label()` for the same reason. Every other
boss-specific mechanic check lives on the Mechanics tab instead.

Details tab
-----------
Every death shown (not capped), each with a chronological damage/heal/absorb/buff timeline
(healing collapses into one expandable group per run), defensive cooldown/consumable status (every
tracked one shown, not just missed ones -- off-cooldown/never-used in orange, still-on-cooldown in
gray, each with icon + Wowhead link + HP% at time of use for consumables), active defensive buffs
at death, raid cooldown usage, potion usage, and avoidable-damage hits (any hit on a
`BossFlaggedAbility` of kind `avoidable_damage` this pull).

Combat potions and Healthstones & healing potions are separate sections, each listing real uses as
chips plus a comma-separated "No X used" line per roster member who didn't use one that pull:
healthstone and healing potion are checked independently, since a raider can use both in one pull.
Healthstone/healing-potion entries also show HP% at use and any officer-flagged heal-absorb debuff
active at that moment.

Player tab
----------
Pick one raider from the pull's roster (class-colored badges, first one selected by default) to
see their whole-fight chronological ability-usage timeline (any `TrackedAbility` kind --
cooldowns/potions/interrupts/dispels, not just around a death), their avoidable-damage hits, and
their death card if they died. All computed live per request from `FightRawEvents`, not stored on
`Fight.analysis` (see `_fight_view_context`).

Avoidable tab
-------------
Every roster member who took at least one avoidable-damage hit this pull, grouped by player and
sorted most-hit-first (`avoidable_by_player`), so repeat offenders surface without clicking through
the Player tab one raider at a time. Players with zero hits are listed separately (`clean_players`)
so the tab still confirms the whole roster was checked, not just who got flagged. Same underlying
`avoidable_hits` list the Details/Player tabs use, just grouped differently.

Buffs tab
---------
Replaces the old `/check_buffs` Discord command: for each officer-configured `RequiredBuffGroup`,
which roster members never picked up any buff from that group's `ability_ids` this pull. Unlike
the rest of this page this can't be derived live from `FightRawEvents` for free the way
avoidable-damage/potion-usage checks can (WCL's `Buffs` `table` data was never stored before
this), so `bot/cogs/logs.py` captures it once at ingestion (`FightRawEvents.buff_tables`) and
computes `Fight.buff_check` alongside `Fight.analysis` for every new pull -- the same "capture
after the pull, not on navigation" pattern Positions uses. Opening the tab is normally just
reading a cached column, with no WCL call. A pull ingested before this existed falls back to a
one-time live capture the first time its Buffs tab is opened (`_capture_buff_tables`,
`GET /logs/<report_id>/fights/<pull>/buffs`), persisting `buff_tables` so it's never fetched live
again. Editing a `RequiredBuffGroup` in /settings/ applies to already-ingested pulls via the same
background reanalyze a `TrackedAbility` change triggers, at no WCL cost, so there's no manual
recheck action on the tab itself.

The tab also has a `RequiredEnchant` section (`bot/wcl_enchants.py`), checking each roster
member's equipped-gear enchants. Unlike the buff-aura check above, this needs no capture/caching
step -- `permanentEnchant` is already present on the per-pull `FightRawEvents.player_details` gear
data captured for every pull -- so it's computed live on every tab open, and a `RequiredEnchant`
edit takes effect immediately with no background reanalyze needed.

Mechanics tab
-------------
Only shown when this pull has anything to show on it (`has_mechanics`): every hardcoded,
non-`BossFlaggedAbility`-configurable mechanic check for the boss this pull is on, one section per
mechanic, each hidden individually if empty the same way they used to be on the Summary tab.
A "Dawn Crystal violations" section lists every hit matched by `dawn_crystal_violations()` (see
`FightRawEvents.dawn_crystal_debuffs`) as "<player> hit by <ability> while holding crystal
(mm:ss)": its own row format, not the chip macro Details' avoidable-damage hits use, since damage
amount/hp% aren't relevant here. A "Ula'tek egg violations" section follows the same format for
`ulatek_egg_violations()` ("<player> hit by/died to <ability> while holding an egg"): reads
`FightRawEvents.debuffs`/`damage_taken`/`deaths` directly, no dedicated ingestion column needed
since everything involved is already boss-sourced. A "Tail Slam violations" section follows the
same format again for `mephitic_thrash_violations()` ("<player> hit by the slam circle that
applies <ability>"): identifies the melee-range slam by its tell-tale double damage_taken event
rather than a distinct ability id, since it shares an id with the raid-wide DoT tick. A "Group
Soak" section shows every occurrence of Twin Fangs' three-wave soak from `group_soak_sequences()`
grouped by occurrence, as four columns: "Not in any soak" (roster members hit by none of the
occurrence's three waves, split into a real assignment miss and, separately, anyone already dead
when the occurrence began so a wipe/earlier death doesn't read as a miss) followed by the three
waves' class-colored player lists.

An "Eternal Venom" section (gated on the debuff actually being present in this fight's
`FightRawEvents.debuffs` -- data-driven, not a boss-name string match, so it's absent on any boss
but Twin Fangs) leads with an "Orb explosions" callout (`caustic_globule_orb_explosions` -- an
explosion is the raid collectively failing to soak an orb in time, not an individual mistake, so
it's never attributed to any one player), followed by the soak-participation view
(`caustic_globule_soak_participation`: per-player waves-soaked/waves-alive rate, total orbs
soaked, and peak stack count, lowest participation first) and the raw per-wave breakdown
(`caustic_globule_soak_waves`). Below that, every flagged stack gain from
`eternal_venom_violations()` grouped by player (orb_exploded excluded), same grouped/sorted-by-
hit-count shape as the Avoidable tab's `avoidable_by_player`, each group additionally carrying
`kind_counts` (a `Counter` of that player's hits by `kind`, rendered as "wave"/"add line"
(untargeted_frontal)/"intermission beam" (beam_hit) counts next to the hit total) so a repeat
offender's failure pattern is visible without opening every chip, with each hit shown as a
`venom_hit_chip` (timestamp + a short label that varies by `kind` -- see that function's
docstring for how each is distinguished), followed by a "Not hit" line listing every roster
member with zero flagged hits (`eternal_venom_clean_players`). This is deliberately the only place
Eternal Venom fails are counted: `eternal_venom_participation()` itself carries no fails field, to
avoid showing the same count two different ways on the same tab.

Positions tab
-------------
Only shown if the boss has any `BossPositionWindow` configured. Every configured window is shown
side by side (captioned, ordered chronologically, up to 3 per row -- this tab uses a wider page
container than the rest of /logs/ to fit them), each a scrubbable/playable SVG replay of every
player's position (and the boss's, rendered as a black square) during that window, captured from
WCL at ingestion time and served straight from Postgres (see `FightPositionCapture`) rather than
fetched live on tab open. There's a scrub bar and play button but no calibration control here: map
alignment is done in /settings/.

Live-raid convenience
---------------------
`/logs/<report_id>/latest` renders the newest pull at a fixed URL (not a redirect) so refreshing
during raid always shows whatever's currently newest. Only while viewing that page does the
browser poll `/logs/<report_id>/latest-pull-id` (a cheap `MAX(pull_number)` query, no WCL API
cost) every 1.5s, showing a dismiss-free banner ("New pull ingested -- click to reload") linking
to `/latest` when a newer pull lands, so officers reviewing a death don't need to guess when the
next pull finished. Browsing the report's pull-card grid or a specific older
`/fights/<pull_number>` page doesn't poll, since those are typically viewed well after the raid
night's over.

Import/delete
-------------
An "Import report" field at the top of /logs/, visible only to the super admin (`POST /logs/import`,
`import_report`, additionally gated on `AppSetting.logs_import_enabled`), manually ingests a single
report by pasting its WCL URL or bare code, through the same
`bot.cogs.logs.ingest_report`/`_ingest_report_data` path the raid-night poller uses -- for seeding
a handful of test reports into an environment (e.g. prod) to configure flagged abilities/position
windows without waiting for the next raid night. Idempotent like the poller: re-submitting the
same report only fetches fights not already stored, and re-submitting a previously-deleted
(`ignored`) report un-ignores and re-ingests it. Delete (entire report, cascading to its pulls) is
also super-admin only.

Boss consistency view
---------------------
`/logs/bosses` lists every ingested `(boss_name, difficulty)` combo with pull count and last-seen
date, linking to `/logs/bosses/<boss-slug>/<difficulty-slug>` (e.g.
`/logs/bosses/midnight-falls/mythic` for `Fight.boss_name="Midnight Falls"`/`difficulty="Mythic"`:
`_slugify`/`_resolve_boss_slug`, resolved back to the real values by a cheap distinct-combo scan
rather than a stored slug column). That page is an all-raiders ability-usage consistency view
across every pull of that boss (most recent raid night first, capped to `CONSISTENCY_MAX_NIGHTS`),
reading only `FightAbilityUsage.usage` and `FightRawEvents.player_details` -- never
`casts`/`Fight.analysis`, both far more expensive to load across many pulls at once (see
`_boss_consistency_context`). `fights (lower(boss_name), difficulty, report_id)` and
`warcraftlogs_reports (ignored, start_time)` have dedicated indexes (migration `0047`) covering
this view's two main queries: functional on `lower(boss_name)` since every lookup already goes
through `func.lower(...)`, rather than a stored lowercase column, since `boss_name` is write-once
at ingest and never updated afterward.

The view is tabbed client-side ("All raiders" / "By player", no server round trip on switch).
"All raiders" groups abilities by kind, each in a collapsible section (click the header to expand)
with per-group "All"/"None" toggles and a live "x of y selected" count; all start unticked,
consumables share one section, and every kind (including ones with nothing configured yet) always
shows so it's visibly ready to be filled in via /settings/. "By player" picks one raider
(class-colored chips built from every attendee seen across the included pulls) and, once picked,
auto-ticks every ability relevant to their class (plus class-less universal consumables) from a
flat alphabetical list rather than the kind-grouped sections: abilities belonging to other classes
are hidden entirely rather than just unticked, since a raider can never use them. Each tab keeps
its own independent tick state, so switching tabs never disturbs the other's selections.

Per-pull ability-use markers are deliberately not pre-rendered into the page. A heavily-farmed
boss (confirmed: Midnight Falls Mythic alone reached 254 pulls / 25,805 recorded uses) made every
use its own always-present `.ability-use` DOM element with a nested tooltip subtree regardless of
whether anything was ticked, which was enough DOM weight on its own (~245k total tags) to crash
the tab on a lower-memory machine the moment any chip/tab interaction touched it. Instead the
server sends the raw per-pull `uses` list as one JSON blob (`pulls_uses_json` in
`_boss_consistency_context`, embedded via a `data-pulls-uses` attribute, same pattern as
`BossPositionWindow`'s `samples_json`) and the client (`rebuildTimelineForTab()` in
`boss_consistency.html`) builds `.ability-use` elements only for abilities currently ticked in the
active tab, clearing and rebuilding on every tab switch, player pick or chip toggle: idle DOM size
then tracks what's actually plotted, not the boss's total history. Selecting a player defers the
(now much cheaper, but still real) rebuild by two animation frames so a "Loading {name}'s usage..."
hint has a chance to paint first, and the ability list stays hidden until filtering completes
rather than flashing unfiltered.

Each tick renders as the ability's own Wowhead icon at its use timestamp with a class-colored
hover tooltip, on a per-pull timeline with a sticky, horizontally-scroll-synced time axis and a
100%-1000% zoom slider (dashed 30s reference gridlines throughout) for separating overlapping
icons. The timeline (`#timeline-scroll`) supports left-click-drag panning -- horizontally within
the zoomed timeline and vertically via the page's own scroll, since the container has no vertical
overflow of its own -- and mouse-wheel zoom over the same range, kept in sync with the slider. A
"Consistency by raider" table underneath gives a compact per-(raider, ability) summary: pulls
attended, uses, median use time, and the 25th-75th percentile window.

Deaths (`kind="death"`, see `FightAbilityUsage.usage`) and battle rez (`kind="battle_res"`) are
filterable timeline entries alongside every other tracked ability, in their own kind sections
("Deaths", "Battle rez"). A death's timeline dot always renders as a fixed skull glyph rather than
the killing ability's icon (which varies pull to pull and would be harder to spot at a glance than
one consistent marker), and an `external`/`battle_res` use's hover tooltip shows who it was cast
on ("X on Y") when a target was resolved.

If a `BossAssignmentNote` exists for this boss+difficulty, a "Plan" row (icons with a yellow ring,
to distinguish from real usage) sits above the time axis, sticky the same way, showing each matched
assignment at its converted absolute time -- filtered by the exact same ability chips/toggles that
control the real timeline below, since the icons share the `.ability-use`/`data-ability` class and
attribute, so no separate filter UI or JS is needed. It's a genuinely separate sticky box from the
axis (not nested inside the horizontally-scrolling timeline container) with its own
width/scrollLeft sync mirroring the axis's approach: nesting it inside the scrolling container was
tried and silently breaks page-level stickiness, since an ancestor with non-`visible` `overflow-x`
forces the browser to compute its `overflow-y` as `auto`, making that container (rather than the
page) the sticky containing block. The box reserves a fixed height tall enough for the tooltip to
pop into, so `overflow-hidden` (deliberately on both axes, not just `-x`, to avoid retriggering
that same quirk) never actually clips it. "Edit assignments"/"Delete" live in the zoom-controls
bar; editing pastes/replaces the raw note text via
`POST /logs/bosses/<boss-slug>/<difficulty-slug>/assignment-note` (`/assignment-note/delete` to
remove), both `require_officer`.

The whole tabs/legend/timeline block stays hidden behind a spinner until the page's init
script has finished computing every group's "x of y selected" count and binding chip listeners,
swapped in in one go, so officers never see the legend render with blank counts and then jump. The
"All"/"None" per-group toggles use the same bordered row-action chrome as other buttons in the app
(not bare text) so they read as clickable.
"""

import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from bot.assignment_notes import parse_assignment_note
from bot.cogs.logs import ingest_report
from bot.tracked_abilities import CONSISTENCY_KINDS, load_tracked_abilities
from bot.wcl_analysis import (
    ETERNAL_VENOM_ABILITY_ID,
    active_debuffs_at,
    actors_from_player_details,
    avoidable_damage_hits,
    build_actor_lookup,
    build_debuff_intervals_by_id,
    build_hp_samples_by_actor,
    caustic_globule_soak_waves,
    character_ability_timeline,
    dawn_crystal_violations,
    eternal_venom_orb_explosions,
    eternal_venom_participation,
    eternal_venom_stack_cap_deaths_context,
    eternal_venom_violations,
    group_soak_death_context,
    group_soak_sequences,
    mephitic_thrash_violations,
    ulatek_egg_violations,
)
from bot.wcl_buffs import capture_buff_tables, missing_buffs_for_fight
from bot.wcl_client import fetch_fight_phase_data, get_token
from bot.wcl_enchants import missing_enchants_for_fight
from bot.wcl_positions import capture_position_window
from shared.app_settings import get_app_settings
from shared.models import (
    Boss,
    BossAssignmentNote,
    BossPositionWindow,
    Fight,
    FightAbilityUsage,
    FightPositionCapture,
    FightRawEvents,
    RequiredBuffGroup,
    RequiredEnchant,
    Tier,
    WarcraftLogsReport,
)
from web.deps import get_session, require_officer, require_super_admin
from web.season import resolve_season

router = APIRouter(prefix="/logs", dependencies=[Depends(require_officer)])
templates = Jinja2Templates(directory="web/templates")

# Mirrors base.html's `class_colors` Jinja global (also duplicated in web/routers/settings.py
# and checks.py): the Buffs tab fragment below is rendered standalone, outside a full page's
# {% extends %} chain, so that global isn't reachable from it.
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

# A boss can accumulate 200+ ingested pulls over a tier (see FightRawEvents.damage_ability_names
# docstring): bound how many raid nights the consistency view pulls in one page load.
CONSISTENCY_MAX_NIGHTS = 15

# Consumables share one legend section (officers think of them as one "did they pop something"
# category, not three distinct cooldown types). Every other kind gets its own section, shown
# even when empty (e.g. "dps" before any dps cooldown has been configured in /settings/ yet) so the
# category is visibly ready to be filled in rather than silently absent.
CONSUMABLE_GROUP = {
    "healthstone": "consumables",
    "healing_potion": "consumables",
    "combat_potion": "consumables",
}
CONSISTENCY_GROUP_ORDER = (
    "defensive",
    "external",
    "raid",
    "healing",
    "dps",
    "battle_res",
    "consumables",
    "death",
)

# Not a real TrackedAbility row (deaths need no officer setup): merged into the same
# abilities/ability_groups/abilities_flat lists as real tracked abilities in
# _boss_consistency_context so the existing chip/filter/stats machinery (built around
# ability.name) plots and tallies deaths with no separate code path.
DEATH_PSEUDO_ABILITY = {
    "name": "Death",
    "kind": "death",
    "wow_class": None,
    "ability_id": None,
    "icon": None,
}


def _err(url: str, msg: str) -> str:
    return f"{url}?msg={quote(msg)}"


_SLUG_RE = re.compile(r"[^a-z0-9]+")

# Difficulty display order on /logs/bosses/ (highest first), independent of ingestion order.
_DIFFICULTY_RANK = {"Mythic": 0, "Heroic": 1, "Normal": 2}


def _slugify(value: str) -> str:
    """ "Midnight Falls" -> "midnight-falls" for readable /logs/bosses/<slug>/<difficulty> URLs
    : Fight has no dedicated slug column (boss_name is captured verbatim from WCL at ingest
     time), so this is applied on the fly both when building a link and when resolving one back
     (see _resolve_boss_slug).
    """
    return _SLUG_RE.sub("-", value.lower()).strip("-")


async def _resolve_boss_slug(
    session: AsyncSession, boss_slug: str, difficulty_slug: str
) -> tuple[str, str] | None:
    """Resolves a /logs/bosses/<boss_slug>/<difficulty_slug> URL back to the real
    Fight.boss_name/difficulty it was slugified from. The distinct-combo scan is cheap (a raid
    tier has at most a few dozen boss/difficulty pairs) and avoids needing a reversible slug
    scheme or a stored slug column.
    """
    rows = await session.execute(select(Fight.boss_name, Fight.difficulty).distinct())
    for boss_name, difficulty in rows:
        if _slugify(boss_name) == boss_slug and difficulty.lower() == difficulty_slug:
            return boss_name, difficulty
    return None


_REPORT_CODE_RE = re.compile(r"reports/([A-Za-z0-9]+)")


def _extract_report_code(value: str) -> str | None:
    """Accepts either a full Warcraft Logs report URL or a bare report code."""
    value = value.strip()
    match = _REPORT_CODE_RE.search(value)
    if match:
        return match.group(1)
    if re.fullmatch(r"[A-Za-z0-9]+", value):
        return value
    return None


def _mmss(timestamp_ms: int) -> str:
    return f"{timestamp_ms // 60_000}:{(timestamp_ms // 1000) % 60:02d}"


def _consistency_axis_ticks(max_duration_ms: int) -> list[dict[str, object]]:
    """Shared mm:ss tick marks for the boss-consistency strip charts, spaced every 30s for
    short fights and every 60s for longer ones so the axis doesn't get crowded."""
    if max_duration_ms <= 0:
        return []
    step_ms = 30_000 if max_duration_ms <= 180_000 else 60_000
    ticks = []
    t = 0
    while t <= max_duration_ms:
        ticks.append(
            {
                "pct": round(100 * t / max_duration_ms, 2),
                "label": f"{t // 60_000}:{(t // 1000) % 60:02d}",
            }
        )
        t += step_ms
    return ticks


_GRIDLINE_STEP_MS = 30_000


def _consistency_gridlines(max_duration_ms: int) -> list[float]:
    """Unlabeled vertical reference lines every 30s, independent of the (coarser, for long
    fights) label spacing in _consistency_axis_ticks: purely so zooming in far still has a
    fixed reference between icons, since the labels alone are too sparse to help at high zoom."""
    if max_duration_ms <= 0:
        return []
    steps = max_duration_ms // _GRIDLINE_STEP_MS
    return [
        round(100 * i * _GRIDLINE_STEP_MS / max_duration_ms, 2)
        for i in range(1, steps + 1)
    ]


async def _get_boss_by_name(session: AsyncSession, boss_name: str) -> Boss | None:
    """Fight.boss_name is a plain string captured from WCL at ingest time, with no FK to Boss --
    matched case-insensitively as a best effort, same as _fight_view_context below.
    """
    return await session.scalar(
        select(Boss).where(func.lower(Boss.name) == boss_name.lower())
    )


async def _assignment_note_context(
    session: AsyncSession,
    boss_name: str,
    difficulty: str,
    abilities: list[dict],
    max_duration_ms: int,
    player_class_by_name: dict[str, str],
) -> dict:
    """Places a boss+difficulty's parsed BossAssignmentNote entries (see
    bot/assignment_notes.py) as icons on the same pct-based time axis the pull rows below use, by
    matching each entry's `spell_id` against `TrackedAbility.ability_id` (no fuzzy name matching
    needed since the note's spell IDs are real WoW spell IDs) and converting its phase-relative
    `time` to an absolute pull time via `Boss.example_phases` (the same phase-offset cache the
    Position Windows form uses). Entries that don't resolve to both a tracked ability and a known
    phase offset are counted but not shown (surfaced as a hint); freeform `text` entries are
    parsed and stored but not displayed yet. `player_class_by_name` (built from the pull
    attendee rosters already loaded by the caller) colors each icon's tooltip name the same way
    the real usage icons below it are colored, when the assigned player has attended a pull.
    """
    empty = {
        "assignment_note": None,
        "assignment_icons": [],
        "assignment_unmatched_count": 0,
    }
    boss = await _get_boss_by_name(session, boss_name)
    if boss is None:
        return empty

    note = await session.scalar(
        select(BossAssignmentNote).where(
            BossAssignmentNote.boss_id == boss.id,
            BossAssignmentNote.difficulty == difficulty,
        )
    )
    if note is None:
        return empty

    ability_by_id = {a["ability_id"]: a for a in abilities if a["ability_id"]}
    # A phase id can recur (e.g. an intermission that loops back to phase 1), so keep the
    # *first* occurrence: "phase 1" in an assignment note means the first time that phase is
    # entered, not a later repeat of it.
    phase_offset_seconds: dict[int, int] = {}
    for p in boss.example_phases or []:
        phase_offset_seconds.setdefault(p["id"], p["seconds"])

    assignment_icons = []
    unmatched_count = 0
    for entry in note.assignments:
        spell_id = entry.get("spell_id")
        if spell_id is None:
            continue
        ability = ability_by_id.get(spell_id)
        phase_start = phase_offset_seconds.get(entry["phase"])
        if ability is None or phase_start is None or not max_duration_ms:
            unmatched_count += 1
            continue
        absolute_ms = (phase_start + entry["time"]) * 1000
        assignment_icons.append(
            {
                "ability_name": ability["name"],
                "icon": ability["icon"],
                "player": entry["player"],
                "class": player_class_by_name.get(entry["player"]),
                "mmss": _mmss(absolute_ms),
                "pct": max(
                    0.0, min(100.0, round(100 * absolute_ms / max_duration_ms, 2))
                ),
            }
        )
    assignment_icons.sort(key=lambda i: i["pct"])

    return {
        "assignment_note": {"raw_text": note.raw_text, "updated_at": note.updated_at},
        "assignment_icons": assignment_icons,
        "assignment_unmatched_count": unmatched_count,
    }


async def _boss_consistency_context(
    boss_name: str, difficulty: str, session: AsyncSession
) -> dict:
    """Ability-usage timing for every raider across every ingested pull of one boss+difficulty,
    most-recent raid night first. Reads only the lean, precomputed `FightAbilityUsage.usage`
    (kept in sync nightly and on any TrackedAbility edit by bot/wcl_reanalyze.py) plus
    `FightRawEvents.player_details` for roster/attendance: never `FightRawEvents.casts` or the
    much larger `Fight.analysis`, since this page needs to page through every pull of a boss at
    once (confirmed against real data: loading raw casts for a 234-pull boss took 3-4s; loading
    Fight.analysis for the same set, dominated by per-death timelines this view doesn't need,
    took ~1.5s on its own).
    """
    night_rows = await session.execute(
        select(WarcraftLogsReport.id, WarcraftLogsReport.start_time)
        .join(Fight, Fight.report_id == WarcraftLogsReport.id)
        .where(
            func.lower(Fight.boss_name) == boss_name.lower(),
            Fight.difficulty == difficulty,
            WarcraftLogsReport.ignored.is_(False),
        )
        .distinct()
        .order_by(WarcraftLogsReport.start_time.desc())
        .limit(CONSISTENCY_MAX_NIGHTS)
    )
    report_ids = [r[0] for r in night_rows]
    empty: dict = {"pulls_included": 0}
    if not report_ids:
        return empty

    fight_rows = await session.execute(
        select(
            Fight.id,
            Fight.pull_number,
            Fight.duration_ms,
            Fight.kill,
            FightAbilityUsage.usage,
            FightRawEvents.player_details,
            WarcraftLogsReport.id,
            WarcraftLogsReport.title,
            WarcraftLogsReport.start_time,
        )
        .join(FightRawEvents, FightRawEvents.fight_id == Fight.id)
        .outerjoin(FightAbilityUsage, FightAbilityUsage.fight_id == Fight.id)
        .join(WarcraftLogsReport, WarcraftLogsReport.id == Fight.report_id)
        .where(
            func.lower(Fight.boss_name) == boss_name.lower(),
            Fight.difficulty == difficulty,
            Fight.report_id.in_(report_ids),
        )
        .order_by(WarcraftLogsReport.start_time.desc(), Fight.pull_number.desc())
    )
    fight_rows = list(fight_rows)
    if not fight_rows:
        return empty

    max_duration_ms = max(row[2] for row in fight_rows)

    pulls = []
    previous_report_id = None
    for row in fight_rows:
        duration_ms, usage = row[2], row[4] or []
        attendees = {
            info["name"]: info["class"]
            for info in build_actor_lookup(actors_from_player_details(row[5])).values()
        }
        pulls.append(
            {
                "report_id": row[6],
                "report_title": row[7],
                "report_date": row[8],
                "pull_number": row[1],
                "duration_ms": duration_ms,
                "kill": row[3],
                "is_new_night": row[6] != previous_report_id,
                "alive_pct": round(100 * duration_ms / max_duration_ms, 2)
                if max_duration_ms
                else 100,
                "attendees": attendees,
                "uses": [
                    {
                        "player": entry["player"],
                        "class": entry["class"],
                        "ability": entry["name"],
                        "icon": entry["icon"],
                        "ability_id": entry["ability_id"],
                        "timestamp_ms": entry["timestamp_ms"],
                        "target": entry.get("target"),
                        "target_class": entry.get("target_class"),
                        "pct": round(100 * entry["timestamp_ms"] / max_duration_ms, 2)
                        if max_duration_ms
                        else 0,
                    }
                    for entry in usage
                ],
            }
        )
        previous_report_id = row[6]

    tracked_abilities = await load_tracked_abilities(session)
    abilities = sorted(
        (
            a
            for a in [*tracked_abilities, DEATH_PSEUDO_ABILITY]
            if a["kind"] in CONSISTENCY_KINDS
        ),
        key=lambda a: (CONSISTENCY_KINDS.index(a["kind"]), a["name"]),
    )
    abilities_by_group: dict[str, list] = defaultdict(list)
    for a in abilities:
        abilities_by_group[CONSUMABLE_GROUP.get(a["kind"], a["kind"])].append(a)
    # Every group is shown, even empty (e.g. "dps" before any dps cooldown has been added in
    # /settings/), so the category is visibly ready to be filled in rather than silently absent.
    ability_groups = [
        {"kind": group_key, "abilities": abilities_by_group[group_key]}
        for group_key in CONSISTENCY_GROUP_ORDER
    ]

    player_class_by_name: dict[str, str] = {}
    for pull in pulls:
        player_class_by_name.update(pull["attendees"])

    assignment_context = await _assignment_note_context(
        session, boss_name, difficulty, abilities, max_duration_ms, player_class_by_name
    )

    roster_players = sorted(
        ({"name": name, "class": cls} for name, cls in player_class_by_name.items()),
        key=lambda p: p["name"],
    )
    # Flat, alphabetical (not grouped by kind) for the "By player" tab: filtered client-side to
    # a given player's own class (plus class-less universal consumables), so there's no need to
    # page through every kind's own section to find abilities relevant to one raider.
    abilities_flat = sorted(abilities, key=lambda a: a["name"].lower())

    return {
        "pulls_included": len(fight_rows),
        "nights_included": len(report_ids),
        "max_duration_ms": max_duration_ms,
        "axis_ticks": _consistency_axis_ticks(max_duration_ms),
        "gridlines": _consistency_gridlines(max_duration_ms),
        "ability_groups": ability_groups,
        "abilities_flat": abilities_flat,
        "roster_players": roster_players,
        **assignment_context,
        "pulls": pulls,
        # Sent to the client as data, not pre-rendered into ~25k+ DOM nodes: a heavily-farmed
        # boss (confirmed: Midnight Falls Mythic alone has 254 pulls / 25,805 recorded uses) made
        # every use its own always-present `.ability-use` element (with a nested tooltip subtree)
        # regardless of whether any ability was even ticked, which was enough DOM weight on its
        # own to crash the tab on a lower-memory machine the moment any chip/tab interaction
        # touched it. The client now creates a use's element only once its ability is actually
        # ticked (see rebuildTimelineForTab() in boss_consistency.html), so idle DOM size tracks
        # what's plotted, not the boss's total history.
        "pulls_uses_json": json.dumps([pull["uses"] for pull in pulls]),
    }


def _boss_pull_numbers(fights: list[Fight]) -> dict[int, int]:
    """Map fight.id -> pull number scoped to that boss+difficulty, restarting at 1 for each
    boss/difficulty pair rather than counting every pull in the report: pulls of different
    bosses interleave chronologically within a report, so Fight.pull_number alone (used for
    routing) doesn't match how officers actually talk about pull count per boss."""
    counts: dict[tuple[str, str], int] = defaultdict(int)
    result = {}
    for fight in sorted(fights, key=lambda f: f.pull_number):
        key = (fight.boss_name.lower(), fight.difficulty)
        counts[key] += 1
        result[fight.id] = counts[key]
    return result


async def _fight_phase_transitions(fight: Fight, report_code: str) -> list[dict] | None:
    """Live-fetch this pull's own phase transitions from WCL (not stored: see
    BossPositionWindow docs on why phase timing isn't cached per pull), for showing exactly how
    far into the encounter a wipe reached. Returns None on any WCL error rather than raising, so
    a transient API hiccup just hides this detail instead of breaking the whole pull page."""
    token = await get_token()
    async with httpx.AsyncClient() as client:
        try:
            phase_data = await fetch_fight_phase_data(
                client, token, report_code, fight.wcl_fight_id
            )
        except httpx.HTTPError:
            return None
    if phase_data is None or not phase_data["phaseTransitions"]:
        return None
    fight_start_ms = phase_data["phaseTransitions"][0]["startTime"]
    return [
        {"id": t["id"], "seconds": round((t["startTime"] - fight_start_ms) / 1000)}
        for t in phase_data["phaseTransitions"]
    ]


async def _fight_view_context(fight: Fight, session: AsyncSession) -> dict:
    """Roster, per-character ability timelines, avoidable-damage hits, and heal-absorb-debuff
    context for the Player tab and the Overview tab's avoidable-damage/potion-usage sections.
    Computed live per request rather than stored on Fight.analysis: see
    bot/wcl_analysis.py:character_ability_timeline/avoidable_damage_hits for why.
    """
    raw = fight.raw_events

    # Fight.boss_name is a plain string captured from WCL at ingest time, with no FK to Boss --
    # matched case-insensitively as a best effort.
    boss = await session.scalar(
        select(Boss)
        .where(func.lower(Boss.name) == fight.boss_name.lower())
        .options(
            selectinload(Boss.flagged_abilities),
            selectinload(Boss.ability_display_names),
            selectinload(Boss.position_windows),
        )
    )
    ability_display_names = {
        entry.ability_id: entry.display_name
        for entry in (boss.ability_display_names if boss else [])
    }

    if raw is None:
        return {
            "roster": [],
            "avoidable_hits": [],
            "avoidable_by_player": [],
            "clean_players": [],
            "dawn_crystal_violations": [],
            "ulatek_egg_violations": [],
            "mephitic_thrash_violations": [],
            "group_soak_sequences": [],
            "group_soak_death_context": {},
            "eternal_venom_violations": [],
            "eternal_venom_clean_players": [],
            "has_eternal_venom": False,
            "caustic_globule_soak_waves": [],
            "caustic_globule_soak_totals": [],
            "caustic_globule_soak_zero_players": [],
            "caustic_globule_soak_participation": [],
            "caustic_globule_orb_explosions": [],
            "character_data": {},
            "potion_usage": [],
            "position_windows": [],
            "ability_display_names": ability_display_names,
        }

    actors = actors_from_player_details(raw.player_details)
    actor_lookup = build_actor_lookup(actors)
    name_to_id = {info["name"]: actor_id for actor_id, info in actor_lookup.items()}
    roster = sorted(
        (
            {"id": actor_id, "name": info["name"], "class": info["class"]}
            for actor_id, info in actor_lookup.items()
        ),
        key=lambda a: a["name"],
    )

    tracked_abilities = await load_tracked_abilities(session)

    flagged = boss.flagged_abilities if boss else []
    position_windows = boss.position_windows if boss else []
    avoidable_ids = {a.ability_id for a in flagged if a.kind == "avoidable_damage"}
    heal_absorb_flagged = [
        {"ability_id": a.ability_id, "name": a.name, "icon": a.icon}
        for a in flagged
        if a.kind == "heal_absorb"
    ]
    avoidable_hits = avoidable_damage_hits(
        raw.damage_taken, raw.debuffs, actor_lookup, avoidable_ids
    )
    crystal_violations = dawn_crystal_violations(
        raw.damage_taken, raw.dawn_crystal_debuffs or [], actor_lookup
    )
    egg_violations = ulatek_egg_violations(
        raw.damage_taken, raw.debuffs, raw.deaths, actor_lookup
    )
    thrash_violations = mephitic_thrash_violations(
        raw.damage_taken, raw.debuffs, actor_lookup
    )

    deaths_by_player = {d["player"]: d for d in fight.analysis.get("deaths", [])}
    soak_sequences = group_soak_sequences(
        raw.damage_taken, deaths_by_player, actor_lookup, roster
    )
    soak_death_context = group_soak_death_context(soak_sequences, deaths_by_player)
    venom_violations = eternal_venom_violations(
        raw.debuffs,
        raw.damage_taken,
        raw.corrosive_spit_casts or [],
        deaths_by_player,
        actor_lookup,
        roster,
    )
    hp_samples_by_actor = build_hp_samples_by_actor(raw.damage_taken, raw.healing)
    debuff_intervals = build_debuff_intervals_by_id(raw.debuffs)

    # fight.analysis["potion_usage"] is stored (computed at ingest/reanalyze) and doesn't know
    # about BossFlaggedAbility config, which can change after ingest: augment live here rather
    # than baking it into the stored analysis, same reasoning as avoidable_hits above.
    potion_usage = [
        {
            **p,
            "active_debuffs": active_debuffs_at(
                debuff_intervals,
                name_to_id[p["player"]],
                p["timestamp_ms"],
                heal_absorb_flagged,
            )
            if p["player"] in name_to_id
            else [],
        }
        for p in fight.analysis.get("potion_usage", [])
    ]

    character_data = {}
    for actor_id, info in actor_lookup.items():
        character_data[actor_id] = {
            "timeline": character_ability_timeline(
                raw.casts,
                actor_id,
                info["class"],
                tracked_abilities,
                hp_samples_by_actor.get(actor_id, ([], [])),
                debuff_intervals,
                heal_absorb_flagged,
            ),
            "avoidable_hits": [
                h for h in avoidable_hits if h["player"] == info["name"]
            ],
            "death": deaths_by_player.get(info["name"]),
        }

    # Avoidable tab: every roster member who took at least one avoidable-damage hit this pull,
    # grouped and sorted by hit count (most-hit first) so it reads as a scan-for-repeat-offenders
    # list rather than an alphabetical roster dump. Players with zero hits are listed separately
    # (clean_players) so the tab still confirms everyone was checked, not just who was flagged.
    hits_by_player: dict[str, list[dict]] = defaultdict(list)
    for hit in avoidable_hits:
        hits_by_player[hit["player"]].append(hit)
    avoidable_by_player = [
        {
            "player": player,
            "class": hits[0]["class"],
            "hits": sorted(hits, key=lambda h: h["timestamp_ms"]),
        }
        for player, hits in hits_by_player.items()
    ]
    avoidable_by_player.sort(key=lambda g: (-len(g["hits"]), g["player"]))
    clean_players = [r for r in roster if r["name"] not in hits_by_player]

    # Same grouped-by-player, most-hit-first shape as avoidable_by_player above, so repeat
    # offenders across pulls are easy to spot at a glance. orb_exploded is excluded here (and
    # from eternal_venom_clean_players below) the same way it's excluded from
    # eternal_venom_participation's fails count: an explosion is a raid-wide failure to soak an
    # orb in time, not an individual mistake, so it gets its own callout instead (see
    # caustic_globule_orb_explosions below).
    venom_hits_by_player: dict[str, list[dict]] = defaultdict(list)
    for hit in venom_violations:
        if hit["kind"] != "orb_exploded":
            venom_hits_by_player[hit["player"]].append(hit)
    venom_violations_by_player = [
        {
            "player": player,
            "class": hits[0]["class"],
            "hits": sorted(hits, key=lambda h: h["timestamp_ms"]),
            "kind_counts": Counter(h["kind"] for h in hits),
        }
        for player, hits in venom_hits_by_player.items()
    ]
    venom_violations_by_player.sort(key=lambda g: (-len(g["hits"]), g["player"]))
    # Only meaningful on Twin Fangs (identified by the debuff actually being present, same
    # data-driven gating as the section's own visibility -- not a boss-name string match):
    # empty on every other boss, so the "not hit" line never shows where it's not relevant.
    has_eternal_venom = any(
        e.get("abilityGameID") == ETERNAL_VENOM_ABILITY_ID for e in raw.debuffs
    )
    venom_clean_players = (
        [r for r in roster if r["name"] not in venom_hits_by_player]
        if has_eternal_venom
        else []
    )
    orb_soak_waves = caustic_globule_soak_waves(
        raw.damage_taken, raw.debuffs, deaths_by_player, actor_lookup, roster
    )
    orb_soak_totals_by_player: dict[str, dict] = {}
    for wave in orb_soak_waves:
        for s in wave["soaks"]:
            total = orb_soak_totals_by_player.setdefault(
                s["player"], {"player": s["player"], "class": s["class"], "count": 0}
            )
            total["count"] += s["count"]
    orb_soak_totals = sorted(
        orb_soak_totals_by_player.values(), key=lambda t: (-t["count"], t["player"])
    )
    orb_soak_zero_players = [
        r for r in roster if r["name"] not in orb_soak_totals_by_player
    ]
    orb_soak_participation = eternal_venom_participation(
        orb_soak_waves, raw.debuffs, deaths_by_player, roster
    )
    orb_explosions = eternal_venom_orb_explosions(
        venom_violations, raw.debuffs, name_to_id
    )
    venom_stack_cap_context = eternal_venom_stack_cap_deaths_context(
        fight.analysis.get("deaths", []), venom_violations, soak_sequences
    )
    # Gates the Mechanics tab itself: present whenever this boss has any hardcoded-mechanic
    # output to show, whether or not this particular pull had any violations (has_eternal_venom
    # is data-driven -- the debuff being present -- rather than a violation count, since the
    # tab's Caustic Globule/participation sections are worth showing even with zero fails).
    has_mechanics = bool(
        crystal_violations
        or egg_violations
        or thrash_violations
        or soak_sequences
        or has_eternal_venom
    )

    return {
        "roster": roster,
        "avoidable_hits": avoidable_hits,
        "avoidable_by_player": avoidable_by_player,
        "clean_players": clean_players,
        "dawn_crystal_violations": crystal_violations,
        "ulatek_egg_violations": egg_violations,
        "mephitic_thrash_violations": thrash_violations,
        "group_soak_sequences": soak_sequences,
        "group_soak_death_context": soak_death_context,
        "eternal_venom_violations": venom_violations_by_player,
        "eternal_venom_clean_players": venom_clean_players,
        "has_eternal_venom": has_eternal_venom,
        "caustic_globule_soak_waves": orb_soak_waves,
        "caustic_globule_soak_totals": orb_soak_totals,
        "caustic_globule_soak_zero_players": orb_soak_zero_players,
        "caustic_globule_soak_participation": orb_soak_participation,
        "caustic_globule_orb_explosions": orb_explosions,
        "eternal_venom_stack_cap_context": venom_stack_cap_context,
        "has_mechanics": has_mechanics,
        "character_data": character_data,
        "potion_usage": potion_usage,
        "position_windows": position_windows,
        "ability_display_names": ability_display_names,
    }


async def _buff_groups_for_boss(
    session: AsyncSession, boss_name: str
) -> tuple[int | None, int | None, list[dict]]:
    """Resolves Fight.boss_name to a Boss.id/Boss.tier_id (case-insensitive, same best-effort
    match as _fight_view_context above) and returns them alongside every RequiredBuffGroup as
    plain dicts (bot.wcl_buffs.missing_buffs_for_fight's expected shape).
    """
    boss_row = (
        await session.execute(
            select(Boss.id, Boss.tier_id).where(
                func.lower(Boss.name) == boss_name.lower()
            )
        )
    ).first()
    boss_id, tier_id = boss_row if boss_row else (None, None)
    buff_groups = [
        {
            "label": g.label,
            "ability_ids": g.ability_ids,
            "boss_id": g.boss_id,
            "tier_id": g.tier_id,
        }
        for g in await session.scalars(select(RequiredBuffGroup))
    ]
    return boss_id, tier_id, buff_groups


async def _enchant_groups(session: AsyncSession) -> list[dict]:
    """Every RequiredEnchant as a plain dict (bot.wcl_enchants.missing_enchants_for_fight's
    expected shape). Not boss-scoped, unlike _buff_groups_for_boss. rank1_enchant_ids isn't
    included: that check doesn't need it, only /settings/'s own listing does (see
    RequiredEnchant's docstring).
    """
    return [
        {"slot": g.slot, "rank2_enchant_ids": g.rank2_enchant_ids}
        for g in await session.scalars(select(RequiredEnchant))
    ]


async def _capture_buff_tables(fight: Fight) -> list[dict]:
    """Fallback for a pull ingested before buff-table capture moved into bot/cogs/logs.py: a
    live WCL fetch, same rationale as _capture_position_window below. Shouldn't be hit for new
    pulls going forward, since capture_buff_tables already runs once at ingestion for those.
    """
    token = await get_token()
    async with httpx.AsyncClient(timeout=60) as client:
        return await capture_buff_tables(
            client,
            token,
            fight.report.report_code,
            fight.wcl_fight_id,
            fight.raw_events.player_details,
        )


@router.get("/", response_class=HTMLResponse)
async def logs_index(
    request: Request,
    expansion: str | None = None,
    season: str | None = None,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    all_seasons, season = await resolve_season(session, expansion, season)

    query = select(WarcraftLogsReport).where(WarcraftLogsReport.ignored.is_(False))
    if season is not None:
        # A report belongs to `season` if any of its fights resolve (by boss name) to a Boss in
        # that season's Tier: but a report with no fights resolving to *any* known Boss (still
        # mid-poll with nothing ingested yet, or every fight's boss has since been deleted from
        # Settings) can't be classified at all, and should still show rather than silently
        # disappear from every season's list.
        matching_reports = (
            select(Fight.report_id)
            .join(Boss, func.lower(Boss.name) == func.lower(Fight.boss_name))
            .join(Tier, Boss.tier_id == Tier.id)
            .where(Tier.season_id == season.id)
        )
        known_reports = select(Fight.report_id).join(
            Boss, func.lower(Boss.name) == func.lower(Fight.boss_name)
        )
        query = query.where(
            or_(
                WarcraftLogsReport.id.in_(matching_reports),
                WarcraftLogsReport.id.not_in(known_reports),
            )
        )
    reports = list(
        await session.scalars(query.order_by(WarcraftLogsReport.start_time.desc()))
    )
    app_settings = await get_app_settings(session)
    return templates.TemplateResponse(
        "logs/index.html",
        {
            "request": request,
            "user": user,
            "reports": reports,
            "all_seasons": all_seasons,
            "current_season": season,
            "logs_import_enabled": app_settings.logs_import_enabled,
        },
    )


@router.post("/import")
async def import_report(
    report_url: str = Form(...),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_super_admin),
) -> RedirectResponse:
    """Manually ingests a single report by URL/code through the same path as the raid-night
    poller (bot.cogs.logs.ingest_report), for pulling a handful of test logs into an
    environment (e.g. prod) to set up flagged abilities/position windows without waiting for
    the next raid night. Gated on AppSetting.logs_import_enabled the same way the form itself
    is hidden, so a stale tab with the form still showing can't bypass the toggle.
    """
    app_settings = await get_app_settings(session)
    if not app_settings.logs_import_enabled:
        raise HTTPException(status_code=404, detail="Not found")

    code = _extract_report_code(report_url)
    if code is None:
        raise HTTPException(
            status_code=400, detail="Could not parse a report code from that URL"
        )
    existing = await session.scalar(
        select(WarcraftLogsReport).where(WarcraftLogsReport.report_code == code)
    )
    if existing is not None and existing.ignored:
        existing.ignored = False
        await session.commit()
    await ingest_report(code)
    report = await session.scalar(
        select(WarcraftLogsReport).where(WarcraftLogsReport.report_code == code)
    )
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found on Warcraft Logs")
    return RedirectResponse(f"/logs/{report.id}", status_code=303)


@router.get("/bosses", response_class=HTMLResponse)
async def bosses_index(
    request: Request,
    expansion: str | None = None,
    season: str | None = None,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    # Fight has no FK to Boss/Tier (see shared/models.py), so a boss's season is resolved by
    # matching Fight.boss_name against a current Boss row by name (same lower() idiom used for
    # BossFlaggedAbility/AbilityDisplayName matching elsewhere): boss names never repeat across
    # seasons, so this is unambiguous.
    all_seasons, season = await resolve_season(session, expansion, season)

    # Boss/Tier are outer-joined (rather than the inner join a season filter alone would need)
    # so a boss whose name no longer matches any current Boss row (renamed/removed in /settings/)
    # still shows up, just sorted after every boss with a known raid position.
    query = (
        select(
            Fight.boss_name,
            Fight.difficulty,
            func.count(Fight.id),
            func.max(WarcraftLogsReport.start_time),
            Boss.order,
            Tier.order,
        )
        .join(WarcraftLogsReport, Fight.report_id == WarcraftLogsReport.id)
        .outerjoin(Boss, func.lower(Boss.name) == func.lower(Fight.boss_name))
        .outerjoin(Tier, Boss.tier_id == Tier.id)
        .where(WarcraftLogsReport.ignored.is_(False))
    )
    if season is not None:
        query = query.where(Tier.season_id == season.id)
    query = query.group_by(Fight.boss_name, Fight.difficulty, Boss.order, Tier.order)
    rows = await session.execute(query)

    by_boss: dict[str, dict] = {}
    for boss_name, difficulty, pull_count, last_seen, boss_order, tier_order in rows:
        group = by_boss.setdefault(
            boss_name,
            {
                "boss_name": boss_name,
                "boss_slug": _slugify(boss_name),
                "sort_key": (
                    tier_order if tier_order is not None else float("inf"),
                    boss_order if boss_order is not None else float("inf"),
                    boss_name,
                ),
                "difficulties": [],
            },
        )
        group["difficulties"].append(
            {
                "difficulty": difficulty,
                "difficulty_slug": difficulty.lower(),
                "pull_count": pull_count,
                "last_seen": last_seen,
            }
        )
    for group in by_boss.values():
        group["difficulties"].sort(
            key=lambda d: _DIFFICULTY_RANK.get(d["difficulty"], 99)
        )
    bosses = sorted(by_boss.values(), key=lambda b: b["sort_key"])

    return templates.TemplateResponse(
        "logs/bosses.html",
        {
            "request": request,
            "user": user,
            "bosses": bosses,
            "all_seasons": all_seasons,
            "current_season": season,
        },
    )


@router.get("/bosses/{boss_slug}/{difficulty_slug}", response_class=HTMLResponse)
async def boss_consistency(
    request: Request,
    boss_slug: str,
    difficulty_slug: str,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    resolved = await _resolve_boss_slug(session, boss_slug, difficulty_slug)
    if resolved is None:
        raise HTTPException(
            status_code=404, detail="No pulls ingested for this boss/difficulty"
        )
    boss_name, difficulty = resolved
    context = await _boss_consistency_context(boss_name, difficulty, session)
    if context["pulls_included"] == 0:
        raise HTTPException(
            status_code=404, detail="No pulls ingested for this boss/difficulty"
        )
    return templates.TemplateResponse(
        "logs/boss_consistency.html",
        {
            "request": request,
            "user": user,
            "boss_name": boss_name,
            "difficulty": difficulty,
            "boss_slug": boss_slug,
            "difficulty_slug": difficulty_slug,
            **context,
        },
    )


@router.post("/bosses/{boss_slug}/{difficulty_slug}/assignment-note")
async def save_assignment_note(
    boss_slug: str,
    difficulty_slug: str,
    raw_text: str = Form(...),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    resolved = await _resolve_boss_slug(session, boss_slug, difficulty_slug)
    if resolved is None:
        raise HTTPException(status_code=404, detail="Boss not found")
    boss_name, difficulty = resolved
    boss = await _get_boss_by_name(session, boss_name)
    if boss is None:
        raise HTTPException(status_code=404, detail="Boss not found")
    back_url = f"/logs/bosses/{boss_slug}/{difficulty_slug}"
    try:
        assignments = parse_assignment_note(raw_text)
    except ValueError as exc:
        return RedirectResponse(url=_err(back_url, str(exc)), status_code=303)

    note = await session.scalar(
        select(BossAssignmentNote).where(
            BossAssignmentNote.boss_id == boss.id,
            BossAssignmentNote.difficulty == difficulty,
        )
    )
    now = datetime.now(tz=timezone.utc)
    if note is None:
        session.add(
            BossAssignmentNote(
                boss_id=boss.id,
                difficulty=difficulty,
                raw_text=raw_text,
                assignments=assignments,
                updated_at=now,
            )
        )
    else:
        note.raw_text = raw_text
        note.assignments = assignments
        note.updated_at = now
    await session.commit()
    return RedirectResponse(url=back_url, status_code=303)


@router.post("/bosses/{boss_slug}/{difficulty_slug}/assignment-note/delete")
async def delete_assignment_note(
    boss_slug: str,
    difficulty_slug: str,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    resolved = await _resolve_boss_slug(session, boss_slug, difficulty_slug)
    if resolved is not None:
        boss_name, difficulty = resolved
        boss = await _get_boss_by_name(session, boss_name)
        if boss is not None:
            await session.execute(
                delete(BossAssignmentNote).where(
                    BossAssignmentNote.boss_id == boss.id,
                    BossAssignmentNote.difficulty == difficulty,
                )
            )
            await session.commit()
    return RedirectResponse(
        url=f"/logs/bosses/{boss_slug}/{difficulty_slug}", status_code=303
    )


@router.get("/{report_id}/latest", response_class=HTMLResponse)
async def latest_pull(
    request: Request,
    report_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    """Renders this report's most recently ingested pull at a fixed URL (rather than
    redirecting to /fights/{pull_number}) so refreshing the same page during raid always
    shows whatever's newest, instead of getting stuck on the pull that was latest when the
    link was first clicked.
    """
    fight = await session.scalar(
        select(Fight)
        .where(Fight.report_id == report_id)
        .options(selectinload(Fight.raw_events), selectinload(Fight.report))
        .order_by(Fight.pull_number.desc())
        .limit(1)
    )
    if fight is None:
        raise HTTPException(status_code=404, detail="No pulls ingested yet")
    return templates.TemplateResponse(
        "logs/fight.html",
        {
            "request": request,
            "user": user,
            "fight": fight,
            "latest_pull_number": fight.pull_number,
            "is_latest_route": True,
            "prev_pull_number": fight.pull_number - 1
            if fight.pull_number > 1
            else None,
            "next_pull_number": None,
            **(await _fight_view_context(fight, session)),
        },
    )


@router.get("/{report_id}/latest-pull-id")
async def latest_pull_id(
    report_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> dict:
    """Cheap poll target for the browser toast: just the highest pull_number ingested so far."""
    pull_number = await session.scalar(
        select(func.max(Fight.pull_number)).where(Fight.report_id == report_id)
    )
    return {"pull_number": pull_number}


@router.get("/{report_id}", response_class=HTMLResponse)
async def report_detail(
    request: Request,
    report_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    report = await session.scalar(
        select(WarcraftLogsReport)
        .where(WarcraftLogsReport.id == report_id)
        .options(selectinload(WarcraftLogsReport.fights))
    )
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")
    fights = sorted(report.fights, key=lambda f: f.pull_number)
    return templates.TemplateResponse(
        "logs/report.html",
        {
            "request": request,
            "user": user,
            "report": report,
            "fights": fights,
            "boss_pull_numbers": _boss_pull_numbers(fights),
        },
    )


@router.post("/{report_id}/delete")
async def delete_report(
    report_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_super_admin),
) -> RedirectResponse:
    report = await session.get(WarcraftLogsReport, report_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")
    fight_ids = list(
        await session.scalars(select(Fight.id).where(Fight.report_id == report_id))
    )
    await session.execute(
        delete(FightRawEvents).where(FightRawEvents.fight_id.in_(fight_ids))
    )
    await session.execute(delete(Fight).where(Fight.report_id == report_id))
    # Marked ignored rather than deleted outright: the report still exists on WCL, so a hard
    # delete would just have the next raid-night poll re-ingest it from scratch.
    report.ignored = True
    await session.commit()
    return RedirectResponse("/logs/", status_code=303)


@router.get("/{report_id}/fights/{pull_number}", response_class=HTMLResponse)
async def fight_detail(
    request: Request,
    report_id: int,
    pull_number: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    fight = await session.scalar(
        select(Fight)
        .where(Fight.pull_number == pull_number, Fight.report_id == report_id)
        .options(selectinload(Fight.raw_events), selectinload(Fight.report))
    )
    if fight is None:
        raise HTTPException(status_code=404, detail="Fight not found")
    latest_pull_number = await session.scalar(
        select(func.max(Fight.pull_number)).where(Fight.report_id == report_id)
    )
    report_code = await session.scalar(
        select(WarcraftLogsReport.report_code).where(WarcraftLogsReport.id == report_id)
    )
    all_fights = list(
        await session.scalars(select(Fight).where(Fight.report_id == report_id))
    )
    return templates.TemplateResponse(
        "logs/fight.html",
        {
            "request": request,
            "user": user,
            "fight": fight,
            "latest_pull_number": latest_pull_number,
            "boss_pull_number": _boss_pull_numbers(all_fights)[fight.id],
            "phase_transitions": await _fight_phase_transitions(fight, report_code),
            "prev_pull_number": pull_number - 1 if pull_number > 1 else None,
            "next_pull_number": pull_number + 1
            if pull_number < latest_pull_number
            else None,
            **(await _fight_view_context(fight, session)),
        },
    )


async def _capture_position_window(
    fight: Fight,
    window: BossPositionWindow,
    report_code: str,
    player_details: dict | list,
) -> FightPositionCapture | None:
    """Fallback for a pull ingested before position capture moved into bot/cogs/logs.py, or a
    window created after its pull already happened: capture_position_window is normally run
    once per (fight, window) right after ingestion, so this live-fetch path shouldn't be hit for
    new pulls going forward.

    Calls bot.wcl_client directly rather than going through the bot process: web already imports
    other bot.* modules (bot.tracked_abilities, bot.wcl_reanalyze) and both containers share the
    same .env, so the WCL credentials are already available here.

    Takes report_code/player_details as plain values rather than an eager-loaded Fight, since
    those are the only two fields this needs out of FightRawEvents/WarcraftLogsReport: both of
    which carry other columns that are multiple MB of JSON per row (damage_taken/healing/casts).
    """
    token = await get_token()
    async with httpx.AsyncClient() as client:
        return await capture_position_window(
            client,
            token,
            report_code,
            fight.wcl_fight_id,
            fight.id,
            player_details,
            window,
        )


@router.get(
    "/{report_id}/fights/{pull_number}/buffs",
    response_class=HTMLResponse,
)
async def fight_buffs(
    request: Request,
    report_id: int,
    pull_number: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    """Serves Fight.buff_check, normally already populated at ingestion time (see
    bot/cogs/logs.py, which captures FightRawEvents.buff_tables and computes this together with
    Fight.analysis for every new pull) -- so this route usually just reads a cached column, same
    as everything else on Fight, with no WCL call and no lazy-on-tab-open cost.

    A pull ingested before buff-table capture existed (buff_tables empty) is the one case that
    still computes here: a one-time live WCL fetch (see _capture_buff_tables), persisted so it's
    never fetched live again after this. A RequiredBuffGroup added/edited/deleted later is
    reflected here automatically too, via the background reanalyze it triggers (see
    bot/wcl_reanalyze.py), which recomputes Fight.buff_check for every fight with buff_tables
    already captured -- no WCL calls either, since that raw data is already unfiltered.
    """
    fight = await session.scalar(
        select(Fight)
        .where(Fight.pull_number == pull_number, Fight.report_id == report_id)
        .options(selectinload(Fight.raw_events), selectinload(Fight.report))
    )
    if fight is None:
        raise HTTPException(status_code=404, detail="Fight not found")
    if fight.buff_check is None:
        raw = fight.raw_events
        if raw is None:
            fight.buff_check = {"groups": None}
        else:
            if not raw.buff_tables:
                raw.buff_tables = await _capture_buff_tables(fight)
            boss_id, tier_id, buff_groups = await _buff_groups_for_boss(
                session, fight.boss_name
            )
            fight.buff_check = {
                "groups": missing_buffs_for_fight(
                    boss_id, tier_id, raw.buff_tables, raw.player_details, buff_groups
                )
            }
        await session.commit()

    raw = fight.raw_events
    enchant_groups = (
        missing_enchants_for_fight(raw.player_details, await _enchant_groups(session))
        if raw is not None
        else None
    )
    return templates.TemplateResponse(
        "logs/_buffs.html",
        {
            "request": request,
            "class_colors": CLASS_COLORS,
            "groups": fight.buff_check["groups"],
            "enchant_groups": enchant_groups,
        },
    )


@router.get(
    "/{report_id}/fights/{pull_number}/positions/{window_id}",
    response_class=HTMLResponse,
)
async def fight_positions(
    request: Request,
    report_id: int,
    pull_number: int,
    window_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    # No eager loading here: the live-fetch fallback below only ever needs report_code and
    # player_details, not the rest of FightRawEvents/WarcraftLogsReport: see
    # _capture_position_window. Fetched as plain columns on a cache miss rather than relationship
    # loads, so a several-MB damage_taken/healing/casts column is never pulled into Python at all.
    fight = await session.scalar(
        select(Fight).where(
            Fight.pull_number == pull_number, Fight.report_id == report_id
        )
    )
    if fight is None:
        raise HTTPException(status_code=404, detail="Fight not found")
    window = await session.scalar(
        select(BossPositionWindow)
        .where(BossPositionWindow.id == window_id)
        .options(selectinload(BossPositionWindow.map_image))
    )
    if window is None:
        raise HTTPException(status_code=404, detail="Position window not found")

    capture = await session.scalar(
        select(FightPositionCapture).where(
            FightPositionCapture.fight_id == fight.id,
            FightPositionCapture.window_id == window_id,
        )
    )
    if capture is None:
        report_code = await session.scalar(
            select(WarcraftLogsReport.report_code).where(
                WarcraftLogsReport.id == fight.report_id
            )
        )
        player_details = await session.scalar(
            select(FightRawEvents.player_details).where(
                FightRawEvents.fight_id == fight.id
            )
        )
        capture = await _capture_position_window(
            fight, window, report_code, player_details
        )
        if capture is not None:
            session.add(capture)
            if window.bounding_box is None:
                window.bounding_box = capture.bounding_box
            await session.commit()

    return templates.TemplateResponse(
        "logs/_positions.html",
        {
            "request": request,
            "user": user,
            "window": window,
            "capture": capture,
            "samples_json": json.dumps(capture.samples) if capture else None,
        },
    )
