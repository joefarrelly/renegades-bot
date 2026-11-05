"""/logs/ -- Warcraft Logs pull review, open to any officer (router-level `require_officer`).
Importing and deleting a report stay `require_super_admin`.

Navigation is list of ingested reports (title, zone, owner, date) -> pulls-as-cards within a
report (kill/wipe badge, wipe % via `Fight.fight_percentage`) -> per-pull review page, tabbed
Summary/Details/Player/Defensives/Avoidable/Buffs/Mechanics/Positions (Summary is the default tab on opening a pull).

Pull numbers shown in both the report's pull-card grid and the per-pull page header
(`_boss_pull_numbers`) are scoped per boss+difficulty (Pull 1/2 on one boss, then Pull 1 again on
the next), not `Fight.pull_number` itself, which counts every pull in the report regardless of
boss and still backs the actual `/logs/<report_id>/fights/<pull_number>` routing/ordering. The
per-pull header also has Prev/Next pull buttons stepping through `Fight.pull_number` (the whole
report's pull order, not scoped to one boss), disabled at pull 1 or the report's latest pull:
`_render_fight_page` (shared by `fight_detail`/`latest_pull`) computes
`prev_pull_number`/`next_pull_number` from `pull_number` and `latest_pull_number` directly,
relying on pull numbers staying contiguous per report (see the reclassified-fight renumbering in
bot/cogs/logs.py) rather than querying for neighbouring rows.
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
via the Wowhead tooltip widget regardless of the display override.

`/logs/bosses/<slug>/<difficulty>` (`_boss_consistency_context`/`boss_consistency.html`)'s ability
chips and plotted-timeline tooltips come from `TrackedAbility`, a different model/id-space entirely
(player-cast cooldowns/potions, not a boss's own damage/debuff mechanics), so a display-name lookup
there is a no-op today -- kept in place anyway so a future "boss casts/abilities" group added to
that page picks up a configured rename automatically. Unlike `ability_link`, only the *visible*
label is resolved there: the client-side matching key tying a plotted use back to its ability-chip
toggle (`data-ability-chip`/`ability` in `pulls_uses_json`) deliberately stays the raw WCL name.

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

Defensives tab
--------------
Every roster member's personal defensive and external presses this pull, one row per player,
grouped Tanks/Healers/DPS from WCL's own role buckets in `player_details` (`_defensive_groups`).
Same per-player timeline the Player tab shows, filtered to the `defensive`/`external`
`TrackedAbility` kinds, so the whole raid's defensive usage reads at a glance instead of one
raider at a time. Players who pressed nothing still get a row saying so, and a player who died
shows their death time, since a press (or lack of one) only means something relative to that.
On Ula'tek, each Grasping Fangs occurrence also gets its own section above the whole-pull rows
(`_tether_defensive_windows`): the same rows filtered to presses from TETHER_DEFENSIVE_WINDOW_MS
before its first tether break to that long after its last, since the breaks stack Blight Vein on
the whole raid and that's the stretch where defensive coverage matters.
Whole-fight like the Player tab: not truncated by "Ignore after N deaths".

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
since everything involved is already boss-sourced. A "Caustic Waves hits" section shows a
full-roster per-raider count from `ulatek_caustic_waves_hits()` of every Caustic Waves hit whether
or not the player held an egg (the egg-carry subset is the "Ula'tek egg violations" section above),
a continuous stand-in counted once rather than once per tick, rendered through `_venom_fails.html`'s
shared `totals_grid` with players never hit shown green at 0; the whole section is hidden on a pull
where nobody was hit. A "Venomous Heart burns" section (from `ulatek_venomous_heart_casts()`) shows,
per burn phase, a full-roster per-raider cast count for the ~20s window the Venomous Heart add is
up, split by target (the Heart itself, Ula'tek's body, a raider, another add, or untargeted --
ground AoE and self cooldowns share that last bucket since WCL cast data can't separate them). Each
burn is a collapsible card and each player row expands to the individual casts; a raider who cast
nothing shows as "dead", "died mm:ss, no casts", or "no casts" per their death state. A "Spectral
Coils tail soaks" section shows every Ula'tek Gore Rattle soak pair from
`spectral_coils_soak_pairs()` (see its docstring), one card per pair: who soaked each of the two
slams (read from the Soul Constrictor debuff applied at each), who soaked neither, and who soaked
both. A "Serpent's Bite leech soaks" section shows every P3 occurrence from `serpents_bite_soaks()`
(see its docstring), one card per cast with the three leech pools side by side: the marked player,
their soakers (whoever's leech ticks landed mostly in that pool, pool read from position at each
tick), plus everyone alive who took no tick and everyone already dead, reconciling to the roster.
A "Grasping Fangs tethers" section shows each occurrence from `grasping_fangs_timeline()`
(see its docstring): the two sides' tethered players, then the breaks grouped into batches split
by each raid-wide Blight Vein drop, each break showing how long after the tethers spawned / the
previous break / the last drop it happened and the resulting Blight Vein stack -- surfacing snap
spread and DoT timing, not a pass/fail. An "Egg pickups" section frames Ula'tek eggs as an
everyone-helps contribution, not an assignment: the intermission (the one Malignant Shell wave
whose carriers' positions split into two teams, from `ulatek_egg_pickups()`) with each carrier's
pickup and deposit counts per team, plus an "outside the intermission" per-raider line from
`ulatek_egg_outside_pickups()` for every other pickup. Team 1 / Team 2 here, on the Grasping
Fangs sides and on the Spectral Coils slam groups are all the same raid-wide assignment
(`ulatek_team_assignment()`, Team 1 breaks its tethers first). Both egg counts also roll up per
raider on the report summary page (`ulatek_egg_intermission_totals` /
`ulatek_egg_outside_totals`). No pass/fail. A "Group
Soak" section shows every occurrence of Twin Fangs' three-wave soak from `group_soak_sequences()`
grouped by occurrence, as four columns: "Not in any soak" (roster members hit by none of the
occurrence's three waves, split into a real assignment miss and, separately, anyone already dead
when the occurrence began so a wipe/earlier death doesn't read as a miss) followed by the three
waves' class-colored player lists. (Group Soak is Ravenous Feast's knockback.) On Mythic, a "Font
soaks" section follows it (`twin_fangs_font_soaks()`, gated on Tainted Blood being present): per
Feast, Left/Right/Middle columns of each knocked group's Tainted Blood tick counts, flagging anyone
whose position put them at a different group's font or who soaked without being knocked. Also
Mythic-only, a "Broodling interrupts" section (`twin_fangs_broodling_waves()`, from
`FightRawEvents.broodling_position_events`): per Rouse the Brood set, every Broodling in spawn
order labelled with its spot and number within its assignment ("Left ranged #2", with the front
spots between the bosses counting toward their side's melee), who kicked it, and
any Visceral Bursts it got off and who they killed, with a footer counting who was alive at
the set's start and who died during it (a `<details>` with names only when either isn't
clean). Run over the full, untruncated pull.

An "Eternal Venom" group of sections (gated on the debuff actually being present in this fight's
`FightRawEvents.debuffs` -- data-driven, not a boss-name string match, so it's absent on any boss
but Twin Fangs), each summary followed by its collapsed-by-default details:

- "Fails": per-player fail totals by kind, plus stack-cap death cards.
- "Fails details": every flagged stack gain from `eternal_venom_violations()` grouped by player
  (orb_exploded excluded), same grouped/sorted-by-hit-count shape as the Avoidable tab's
  `avoidable_by_player`, each group additionally carrying `kind_counts` (a `Counter` of that
  player's hits by `kind`, rendered as "wave"/"orb spawn"/"add line" (untargeted_frontal)/
  "intermission beam" (beam_hit)/"unknown cause" counts next to the hit total) so a repeat offender's failure pattern is visible
  without opening every chip, with each hit shown as a `venom_hit_chip`, followed by a "Not hit"
  line (`eternal_venom_clean_players`).
- "Orb soaks": per-player total orbs soaked (`caustic_globule_soak_counts`, death-dropped orbs
  included).
- "Orb soaks details": an "Orb explosions" callout (`caustic_globule_orb_explosions` -- an
  explosion is the raid collectively failing to soak an orb in time, not an individual mistake,
  so it's never attributed to any one player), then one card per orb set
  (`caustic_globule_soak_waves`, numbered "Orb set N", death-orb clusters excluded). On Mythic
  only, every player chip in a set card expands into that player's history of every stack
  gained/removed and its cause (plus any Group Soak they missed entirely, as a red 0), and anyone
  who came out of the set over N + 1 stacks is highlighted (`caustic_globule_set_stack_histories`).

Positions tab
-------------
Only shown if the boss has any `BossPositionWindow` configured. Every configured window is shown
side by side (captioned, in the officer's drag-to-reorder order from /settings/ --
`BossPositionWindow.sort_order` -- up to 3 per row -- this tab uses a wider page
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
from typing import Any, Literal
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, selectinload

from bot.assignment_notes import parse_assignment_note
from bot.cogs.logs import delete_fights, ingest_report
from bot.tracked_abilities import CONSISTENCY_KINDS, load_tracked_abilities
from bot.wcl_analysis import (
    COILED_ALTAR_MIND_CONTROL_ABILITY_ID,
    ETERNAL_VENOM_ABILITY_ID,
    VISCERAL_BURST_ABILITY_ID,
    active_debuffs_at,
    actors_from_player_details,
    avoidable_damage_hits,
    build_actor_lookup,
    build_debuff_intervals_by_id,
    build_hp_samples_by_actor,
    caustic_globule_set_stack_histories,
    caustic_globule_soak_counts,
    caustic_globule_soak_waves,
    character_ability_timeline,
    coiled_altar_deathguard_deaths,
    coiled_altar_ghost_collision_deaths,
    coiled_altar_ghost_collisions,
    coiled_altar_ghost_movers,
    coiled_altar_gravebound_deaths,
    coiled_altar_mind_control_deaths,
    coiled_altar_soak_death_context,
    coiled_altar_soak_participation,
    coiled_altar_soak_sequences,
    coiled_altar_unnerving_fixation_violations,
    coiled_altar_wail_of_terror_interrupts,
    dawn_crystal_violations,
    entombed_sentinels_big_soaks,
    entombed_sentinels_green_circle_soaks,
    entombed_sentinels_helical_toxins_collisions,
    entombed_sentinels_helical_toxins_numbers,
    entombed_sentinels_mark_extensions,
    entombed_sentinels_mark_stack_caps,
    entombed_sentinels_mark_violations,
    entombed_sentinels_protovenom_eruptions,
    entombed_sentinels_shifting_protovenom_pairs,
    entombed_sentinels_sides,
    eternal_venom_orb_explosions,
    eternal_venom_stack_cap_deaths_context,
    eternal_venom_stack_causes,
    eternal_venom_violations,
    grasping_fangs_timeline,
    group_soak_death_context,
    group_soak_sequences,
    lost_explorers_mighty_thud_soaks,
    serpents_bite_soaks,
    twin_fangs_broodling_waves,
    twin_fangs_font_soaks,
    spectral_coils_soak_pairs,
    sszorak_mutilate_soaks,
    ulatek_caustic_waves_hits,
    ulatek_egg_outside_pickups,
    ulatek_egg_pickups,
    ulatek_egg_violations,
    ulatek_team_assignment,
    ulatek_venomous_heart_casts,
)
from bot.wcl_buffs import capture_buff_tables, missing_buffs_for_fight
from bot.wcl_client import fetch_fight_phase_data, get_token
from bot.wcl_enchants import missing_enchants_for_fight
from bot.wcl_positions import capture_position_window
from shared.app_settings import get_app_settings
from shared.models import (
    AbilityDisplayName,
    Boss,
    BossAssignmentNote,
    BossFlaggedAbility,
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

    # ability_display_names is only ever populated for a boss's own damage/debuff mechanics
    # today (see AbilityDisplayName), so this is a no-op against the player cooldowns/potions
    # tracked here -- kept anyway so boss casts/abilities, once added to this page's own ability
    # groups, pick up a configured rename automatically rather than needing this plumbed in
    # again later.
    boss = await _get_boss_by_name(session, boss_name)
    ability_display_names = (
        dict(
            (
                await session.execute(
                    select(
                        AbilityDisplayName.ability_id, AbilityDisplayName.display_name
                    ).where(AbilityDisplayName.boss_id == boss.id)
                )
            ).all()
        )
        if boss
        else {}
    )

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
                        # "ability" stays the raw name -- it's the matching key the client uses
                        # to tie a plotted use back to its ability-chip toggle (see
                        # boss_consistency.html's data-ability-chip/data-ability). Only
                        # "ability_display" (the tooltip's visible text) is ever resolved to a
                        # configured AbilityDisplayName.
                        "ability": entry["name"],
                        "ability_display": ability_display_names.get(
                            entry["ability_id"], entry["name"]
                        ),
                        # "kind" lets the client style a boss-mechanic marker
                        # (avoidable_damage/heal_absorb, see
                        # bot/wcl_analysis.py:boss_ability_usage_entries) differently from a
                        # player-cast one: see buildAbilityUseEl's isBoss check.
                        "kind": entry["kind"],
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
            {
                **a,
                "display_name": ability_display_names.get(a["ability_id"], a["name"]),
            }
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

    # Boss mechanics, kept out of `abilities`/`abilities_flat` above (and so out of the "By
    # player" tab and assignment-note matching): those are all player-cast, while a
    # BossFlaggedAbility is something that happens *to* a raider (see
    # bot/wcl_analysis.py:boss_ability_usage_entries, which is what actually produces this
    # group's plotted markers, merged into FightAbilityUsage.usage at reanalyze time). Own
    # section (kind="boss") so officers can visually tell "the boss did this" apart from "a
    # raider used this" at a glance, per boss_consistency.html's data-kind="boss" styling.
    boss_abilities = sorted(
        (
            {
                "name": a.name,
                "kind": a.kind,
                "ability_id": a.ability_id,
                "icon": a.icon,
                "display_name": ability_display_names.get(a.ability_id, a.name),
            }
            for a in (
                await session.scalars(
                    select(BossFlaggedAbility).where(
                        BossFlaggedAbility.boss_id == boss.id
                    )
                )
            )
        )
        if boss
        else [],
        key=lambda a: a["name"],
    )
    ability_groups.append({"kind": "boss", "abilities": boss_abilities})

    # Boss casts/timers: every distinct NPC-sourced cast seen across the pulls just loaded (see
    # bot/wcl_analysis.py:boss_cast_usage_entries, FightRawEvents.boss_casts), a much broader,
    # uncurated companion to the BossFlaggedAbility group above -- every boss ability and add
    # cast, not just the ones officers have flagged as avoidable damage/heal absorb. Derived by
    # scanning `pulls`' already-loaded uses rather than a separate query, since that data is
    # already in memory. Renamed the same way as any other boss ability, via /settings/'s
    # existing Ability Display Names search (which unions in
    # FightRawEvents.boss_cast_ability_names -- see web/routers/settings.py:
    # search_avoidable_abilities's `include_boss_casts`).
    boss_cast_abilities: dict[str, dict] = {}
    for pull in pulls:
        for use in pull["uses"]:
            if use["kind"] != "boss_cast" or use["ability"] in boss_cast_abilities:
                continue
            boss_cast_abilities[use["ability"]] = {
                "name": use["ability"],
                "kind": "boss_cast",
                "ability_id": use["ability_id"],
                "icon": use["icon"],
                "display_name": use["ability_display"],
            }
    ability_groups.append(
        {
            "kind": "boss_cast",
            "abilities": sorted(boss_cast_abilities.values(), key=lambda a: a["name"]),
        }
    )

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


def _events_at_or_before(
    events: list[dict[str, Any]], cutoff_ms: int | None
) -> list[dict]:
    """events unchanged if cutoff_ms is None, otherwise only those at or before it -- shared by
    _fight_mechanics_context's max_deaths truncation for every raw WCL event list it reads
    (they all key their own timestamp as "timestamp", the raw-event convention; the *derived*
    dicts this module and bot/wcl_analysis.py build from them use "timestamp_ms" instead, which
    is why the cutoff itself -- a death's timestamp_ms -- is passed in already resolved rather
    than recomputed here).
    """
    if cutoff_ms is None:
        return events
    return [e for e in events if e.get("timestamp", 0) <= cutoff_ms]


async def _fight_mechanics_context(
    fight: Fight,
    session: AsyncSession,
    max_deaths: int = 0,
    boss: Boss | None | Literal[False] = False,
    include_cast_analysis: bool = True,
) -> dict:
    """Roster and every hardcoded-mechanic/avoidable-damage breakdown for one pull -- the
    Avoidable and Mechanics tabs' data. Split out from _fight_view_context (which adds the
    Player tab's per-character timelines and potion usage on top) so the report-level per-boss
    summary page (/logs/{report_id}/summary, see _aggregate_boss_summary) can call this alone
    once per pull without paying for timeline/potion computation it doesn't use.

    Computed live per request rather than stored on Fight.analysis: see
    bot/wcl_analysis.py:avoidable_damage_hits for why.

    max_deaths, when > 0, truncates every event/violation computed here to whatever happened at
    or before this pull's max_deaths-th death (by fight.analysis["deaths"]' timestamp order):
    once that many raiders are down, a pull is usually already being called, and the flailing
    that follows (people getting hit running back, dying to raid damage they'd normally survive)
    isn't a real assignment/execution mistake worth counting. This is the report summary page's
    "ignore after N deaths" filter (see _aggregate_boss_summary); 0, the default, truncates
    nothing, which keeps fight_detail/latest_pull's per-pull view (always called with the
    default) unaffected. Deaths past the cutoff are dropped from what this function treats as
    "this pull's deaths" everywhere (deaths_by_player, group_soak_death_context, stack-cap
    context) as well as from the event lists, so a pull with fewer than max_deaths deaths total
    is simply left untruncated.

    boss, when passed, skips this function's own Boss lookup (a fresh SELECT plus a
    flagged_abilities selectinload every call otherwise) -- the report summary page calls this
    once per pull for every pull in a report, and every pull of the same boss+difficulty shares
    the exact same Boss row, so the caller looks it up once per group instead (see
    report_boss_summary). The default (the sentinel False, not None) means "look it up here";
    pass boss=None explicitly only if the caller has already confirmed no matching Boss exists.

    include_cast_analysis gates the breakdowns that read FightRawEvents.casts/buffs/healing (the
    Ula'tek "Venomous Heart burns" section, and Coiled Altar's ghost-collision likely-mover
    verdict, which reads player facing samples from them). The summary route defers those
    columns (casts alone is the single largest, ~3-4s to load across a big boss's pulls) and
    rolls neither section up, so it passes False; the per-pull views leave it True.
    """
    raw = fight.raw_events

    # Fight.boss_name is a plain string captured from WCL at ingest time, with no FK to Boss --
    # matched case-insensitively as a best effort.
    if boss is False:
        boss = await session.scalar(
            select(Boss)
            .where(func.lower(Boss.name) == fight.boss_name.lower())
            .options(selectinload(Boss.flagged_abilities))
        )

    if raw is None:
        return {
            "roster": [],
            "avoidable_hits": [],
            "avoidable_by_player": [],
            "clean_players": [],
            "dawn_crystal_violations": [],
            "ulatek_egg_violations": [],
            "ulatek_caustic_waves_hits": [],
            "ulatek_venomous_heart_casts": [],
            "ulatek_egg_pickups": [],
            "ulatek_egg_outside_pickups": [],
            "spectral_coils_soak_pairs": [],
            "serpents_bite_soaks": [],
            "grasping_fangs_timeline": [],
            "group_soak_sequences": [],
            "group_soak_death_context": {},
            "twin_fangs_font_soaks": [],
            "twin_fangs_broodling_waves": [],
            "twin_fangs_visceral_burst_icon": None,
            "coiled_altar_soak_sequences": [],
            "coiled_altar_soak_participation": {},
            "coiled_altar_soak_death_context": {},
            "eternal_venom_violations": [],
            "eternal_venom_clean_players": [],
            "has_eternal_venom": False,
            "caustic_globule_soak_waves": [],
            "caustic_globule_set_stack_histories": {},
            "caustic_globule_soak_totals": [],
            "caustic_globule_soak_zero_players": [],
            "caustic_globule_orb_explosions": [],
            "eternal_venom_stack_cap_context": {},
            "coiled_altar_mind_control_deaths": set(),
            "coiled_altar_mind_control_icon": None,
            "coiled_altar_deathguard_deaths": set(),
            "coiled_altar_gravebound_deaths": set(),
            "coiled_altar_wail_of_terror_interrupts": [],
            "coiled_altar_unnerving_fixation_violations": [],
            "coiled_altar_ghost_collisions": [],
            "coiled_altar_ghost_collision_deaths": {},
            "coiled_altar_ghost_movers": {},
            "entombed_sides": {"left_players": [], "right_players": []},
            "entombed_green_circle_soaks": [],
            "entombed_big_soaks": [],
            "entombed_helical_toxins_numbers": [],
            "entombed_helical_toxins_collisions": [],
            "entombed_protovenom_pairs": [],
            "entombed_protovenom_eruptions": [],
            "entombed_mark_violations": [],
            "entombed_mark_extensions": [],
            "entombed_mark_stack_caps": [],
            "lost_explorers_mighty_thud_soaks": [],
            "sszorak_mutilate_soaks": [],
            "has_mechanics": False,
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

    deaths_sorted = sorted(
        fight.analysis.get("deaths", []), key=lambda d: d["timestamp_ms"]
    )
    cutoff_ms = (
        deaths_sorted[max_deaths - 1]["timestamp_ms"]
        if max_deaths and len(deaths_sorted) >= max_deaths
        else None
    )
    deaths = deaths_sorted[:max_deaths] if cutoff_ms is not None else deaths_sorted
    damage_taken = _events_at_or_before(raw.damage_taken, cutoff_ms)
    debuffs = _events_at_or_before(raw.debuffs, cutoff_ms)
    dawn_crystal_debuffs = _events_at_or_before(
        raw.dawn_crystal_debuffs or [], cutoff_ms
    )
    wcl_deaths = _events_at_or_before(raw.deaths, cutoff_ms)
    corrosive_spit_casts = _events_at_or_before(
        raw.corrosive_spit_casts or [], cutoff_ms
    )

    flagged = boss.flagged_abilities if boss else []
    avoidable_ids = {a.ability_id for a in flagged if a.kind == "avoidable_damage"}
    avoidable_hits = avoidable_damage_hits(
        damage_taken, debuffs, actor_lookup, avoidable_ids
    )
    crystal_violations = dawn_crystal_violations(
        damage_taken, dawn_crystal_debuffs, actor_lookup
    )
    egg_violations = ulatek_egg_violations(
        damage_taken, debuffs, wcl_deaths, actor_lookup
    )
    caustic_waves_hits = ulatek_caustic_waves_hits(damage_taken, actor_lookup, roster)

    deaths_by_player = {d["player"]: d for d in deaths}
    full_deaths_by_player = {d["player"]: d for d in deaths_sorted}
    # Untruncated raw.casts/raw.boss_casts/full_deaths_by_player -- burn-phase cast participation
    # is unrelated to how many deaths came before, same reasoning as egg pickups / Spectral Coils.
    venomous_heart_casts = (
        ulatek_venomous_heart_casts(
            raw.casts,
            raw.boss_casts or [],
            full_deaths_by_player,
            actor_lookup,
            roster,
        )
        if include_cast_analysis
        else []
    )
    # Ula'tek's two fixed raid teams (empty for every other boss), so the tether, Spectral Coils
    # and egg views all label the same players Team 1 / Team 2. Roster from the intermission
    # split, oriented so Team 1 is the team that breaks its tethers first.
    ulatek_team = ulatek_team_assignment(
        raw.debuffs,
        raw.damage_taken,
        raw.boss_casts or [],
        full_deaths_by_player,
        actor_lookup,
        roster,
    )
    # Full, untruncated boss_casts/debuffs, same reasoning as coiled_altar_sequences below --
    # a missed soak is a missed soak no matter how many deaths came before it in the pull.
    spectral_coils_pairs = spectral_coils_soak_pairs(
        raw.boss_casts or [],
        raw.debuffs,
        full_deaths_by_player,
        actor_lookup,
        roster,
        team_by_player=ulatek_team,
    )
    # Untruncated boss_casts/debuffs/damage_taken -- a missed leech soak is a missed soak no
    # matter how many deaths came before it, same reasoning as Spectral Coils above.
    serpents_bite = serpents_bite_soaks(
        raw.boss_casts or [],
        raw.debuffs,
        raw.damage_taken,
        full_deaths_by_player,
        actor_lookup,
        roster,
    )
    # Untruncated debuffs -- the tether timeline is about snap/Blight-Vein timing, unrelated to
    # how many deaths came before it.
    grasping_fangs = grasping_fangs_timeline(
        raw.debuffs, actor_lookup, roster, team_by_player=ulatek_team
    )
    # Untruncated debuffs/damage_taken -- egg pickups are a contribution count unrelated to how
    # many deaths came before, same reasoning as the tether timeline above.
    egg_pickups = ulatek_egg_pickups(
        raw.debuffs,
        raw.damage_taken,
        full_deaths_by_player,
        actor_lookup,
        roster,
        team_by_player=ulatek_team,
    )
    egg_outside_pickups = ulatek_egg_outside_pickups(
        raw.debuffs, egg_pickups, actor_lookup, roster
    )
    soak_sequences = group_soak_sequences(
        damage_taken, deaths_by_player, actor_lookup, roster
    )
    soak_death_context = group_soak_death_context(soak_sequences, deaths_by_player)
    font_soaks = twin_fangs_font_soaks(
        soak_sequences, debuffs, damage_taken, actor_lookup, roster
    )
    # Unlike the max_deaths-truncated mechanics above (whose per-hit/violation counts really do
    # turn into noise once a pull is already being called), a wrongly-labeled death is still
    # wrongly labeled no matter how many deaths came before it, and the Summary tab's "First
    # deaths" list always shows every death regardless of max_deaths -- so these run over the
    # full, untruncated deaths/damage_taken/debuffs rather than the cut-down variables above
    # (full_deaths_by_player is built alongside deaths_by_player near the top of this function).
    coiled_altar_sequences = coiled_altar_soak_sequences(
        raw.damage_taken, raw.debuffs, actor_lookup, full_deaths_by_player, roster
    )
    coiled_altar_participation = coiled_altar_soak_participation(
        coiled_altar_sequences, full_deaths_by_player, roster
    )
    coiled_altar_death_context = coiled_altar_soak_death_context(
        coiled_altar_sequences, full_deaths_by_player
    )
    venom_violations = eternal_venom_violations(
        debuffs,
        damage_taken,
        corrosive_spit_casts,
        deaths_by_player,
        actor_lookup,
        roster,
    )
    # Untruncated debuffs/damage_taken -- a missed side stack is a missed stack no matter how
    # many deaths came before it, same reasoning as Spectral Coils above.
    entombed_sides = entombed_sentinels_sides(raw.debuffs, actor_lookup, roster)
    entombed_green_circles = entombed_sentinels_green_circle_soaks(
        raw.damage_taken, entombed_sides, actor_lookup, roster
    )
    entombed_big_soaks = entombed_sentinels_big_soaks(
        raw.debuffs,
        raw.damage_taken,
        entombed_sides,
        full_deaths_by_player,
        actor_lookup,
        roster,
    )
    # Untruncated debuffs/damage_taken, same reasoning as the sides above -- who had what number
    # is unrelated to how many deaths came before it in the pull. full_deaths_by_player (not the
    # max_deaths-truncated deaths_by_player) so a player who died well before max_deaths was hit
    # still shows as dead rather than silently missing from the round.
    entombed_helical_toxins_numbers = entombed_sentinels_helical_toxins_numbers(
        raw.debuffs, raw.damage_taken, full_deaths_by_player, actor_lookup, roster
    )
    # Untruncated debuffs, same reasoning as above -- who collided with whom, and in what order,
    # is unrelated to how many deaths came before it in the pull.
    entombed_helical_toxins_collisions = entombed_sentinels_helical_toxins_collisions(
        raw.debuffs, full_deaths_by_player, actor_lookup, roster
    )
    # Untruncated debuffs, Mythic-only Shifting Protovenom pair-clear mechanic -- unrelated to
    # how many deaths came before it in the pull, same reasoning as above. entombed_sides (from
    # earlier) disambiguates a same-tick 4-player merge into its real two same-side pairs.
    entombed_protovenom_pairs = entombed_sentinels_shifting_protovenom_pairs(
        raw.debuffs, entombed_sides, actor_lookup, roster
    )
    # Untruncated debuffs/damage_taken -- unrelated to Shifting Protovenom pairing itself (a
    # marked player can trigger this without ever failing to clear), and to how many deaths came
    # before it.
    entombed_protovenom_eruptions = entombed_sentinels_protovenom_eruptions(
        raw.debuffs, raw.damage_taken, actor_lookup, roster
    )
    # max_deaths-truncated debuffs/boss_casts, unlike the entombed mechanics above: once the raid
    # is wiping, both Sentinels stack on everyone and Mark stacks rain onto the whole raid, so
    # every dying player picks up the "wrong" Mark in the final seconds -- noise, not positioning
    # mistakes. Cutting at the max_deaths-th death keeps this to real mid-pull errors.
    entombed_mark_violations = entombed_sentinels_mark_violations(
        debuffs,
        _events_at_or_before(raw.boss_casts or [], cutoff_ms),
        entombed_sides,
        actor_lookup,
        roster,
    )
    # Same max_deaths-truncated inputs and reasoning as Mark violations above -- extensions are a
    # strict subset of those wrong stacks.
    entombed_mark_extensions = entombed_sentinels_mark_extensions(
        debuffs,
        _events_at_or_before(raw.boss_casts or [], cutoff_ms),
        entombed_sides,
        actor_lookup,
        roster,
    )
    # Same truncated inputs again -- an over-cap Mark stack in the final wiping seconds (both
    # Sentinels dumping stacks on everyone) is noise, not a positioning mistake.
    entombed_mark_stack_caps = entombed_sentinels_mark_stack_caps(
        debuffs,
        _events_at_or_before(raw.boss_casts or [], cutoff_ms),
        entombed_sides,
        actor_lookup,
        roster,
    )
    # Untruncated damage_taken/full_deaths_by_player, same reasoning as the entombed mechanics
    # above -- a missed Mighty Thud soak is a missed soak no matter how many deaths came before it.
    lost_explorers_mighty_thud = lost_explorers_mighty_thud_soaks(
        raw.damage_taken, full_deaths_by_player, actor_lookup, roster
    )
    # Untruncated damage_taken/full_deaths_by_player, same reasoning as above -- a missed Mutilate
    # soak is a missed soak no matter how many deaths came before it.
    sszorak_mutilate = sszorak_mutilate_soaks(
        raw.damage_taken, full_deaths_by_player, actor_lookup, roster
    )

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
    # from eternal_venom_clean_players below): an explosion is a raid-wide failure to soak an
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
    # Checked against the untruncated raw.debuffs regardless of max_deaths -- this is "does this
    # boss have Eternal Venom at all", not "did the truncated window happen to contain one".
    has_eternal_venom = any(
        e.get("abilityGameID") == ETERNAL_VENOM_ABILITY_ID for e in raw.debuffs
    )
    venom_clean_players = (
        [r for r in roster if r["name"] not in venom_hits_by_player]
        if has_eternal_venom
        else []
    )
    orb_soak_waves = caustic_globule_soak_waves(
        damage_taken, debuffs, deaths_by_player, actor_lookup, roster
    )
    # The N + 1 stacks-per-set budget is a Mythic strategy; Heroic has no such budget.
    orb_set_stack_histories = (
        caustic_globule_set_stack_histories(
            orb_soak_waves,
            debuffs,
            eternal_venom_stack_causes(
                debuffs, damage_taken, corrosive_spit_casts, actor_lookup
            ),
            roster,
            soak_sequences,
        )
        if fight.difficulty == "Mythic"
        else {}
    )
    orb_soak_counts = caustic_globule_soak_counts(damage_taken, actor_lookup)
    orb_soak_totals = sorted(
        (
            {
                "player": r["name"],
                "class": r["class"],
                "count": orb_soak_counts[r["name"]],
            }
            for r in roster
            if r["name"] in orb_soak_counts
        ),
        key=lambda t: (-t["count"], t["player"]),
    )
    orb_soak_zero_players = [r for r in roster if r["name"] not in orb_soak_counts]
    orb_explosions = eternal_venom_orb_explosions(venom_violations, debuffs, name_to_id)
    venom_stack_cap_context = eternal_venom_stack_cap_deaths_context(
        deaths, venom_violations, soak_sequences
    )
    # Full, untruncated deaths_sorted/raw.debuffs, same reasoning as coiled_altar_sequences above.
    mind_control_deaths = coiled_altar_mind_control_deaths(
        deaths_sorted, raw.debuffs, name_to_id
    )
    mind_control_icon = next(
        (
            e.get("ability_icon")
            for e in raw.debuffs
            if e.get("abilityGameID") == COILED_ALTAR_MIND_CONTROL_ABILITY_ID
        ),
        None,
    )
    deathguard_deaths = coiled_altar_deathguard_deaths(deaths_sorted, raw.boss_casts)
    gravebound_deaths = coiled_altar_gravebound_deaths(
        deaths_sorted, raw.debuffs, name_to_id
    )
    wail_of_terror_interrupts = coiled_altar_wail_of_terror_interrupts(
        raw.interrupts, raw.boss_casts, actor_lookup
    )
    # Untruncated -- a missed kick is a missed kick no matter how many deaths came before it.
    broodling_waves = twin_fangs_broodling_waves(
        raw.boss_casts or [],
        raw.interrupts or [],
        raw.broodling_position_events or [],
        damage_taken=raw.damage_taken,
        deaths=raw.deaths,
        actor_lookup=actor_lookup,
        fight_duration_ms=fight.duration_ms,
    )
    visceral_burst_icon = next(
        (
            e.get("ability_icon")
            for e in raw.boss_casts or []
            if e.get("abilityGameID") == VISCERAL_BURST_ABILITY_ID
        ),
        None,
    )
    # Full, untruncated raw.debuffs, same reasoning as coiled_altar_sequences above -- a missed
    # ghost is a real mistake no matter how many deaths came before.
    fixation_violations = coiled_altar_unnerving_fixation_violations(
        raw.debuffs, actor_lookup
    )
    # Full, untruncated raw.debuffs/deaths_sorted -- a collision chain often kills several
    # players in a row, so truncating at the death cutoff would cut a chain off mid-way.
    ghost_collisions = coiled_altar_ghost_collisions(
        raw.debuffs, deaths_sorted, actor_lookup
    )
    ghost_collision_deaths = coiled_altar_ghost_collision_deaths(ghost_collisions)
    # Player facing samples come from every position-carrying event list, casts/buffs/healing
    # included -- gated like the Venomous Heart section (see include_cast_analysis); the summary
    # page doesn't show collisions anyway.
    ghost_movers = (
        coiled_altar_ghost_movers(
            ghost_collisions,
            raw.debuffs,
            raw.coiled_altar_ghost_spawns,
            [raw.damage_taken, raw.healing, raw.casts, raw.buffs, raw.debuffs],
            actor_lookup,
        )
        if include_cast_analysis
        else {}
    )
    # Gates the Mechanics tab itself: present whenever this boss has any hardcoded-mechanic
    # output to show, whether or not this particular pull had any violations (has_eternal_venom
    # is data-driven -- the debuff being present -- rather than a violation count, since the
    # tab's Caustic Globule/participation sections are worth showing even with zero fails).
    has_mechanics = bool(
        crystal_violations
        or egg_violations
        or caustic_waves_hits
        or venomous_heart_casts
        or spectral_coils_pairs
        or serpents_bite
        or grasping_fangs
        or egg_pickups
        or egg_outside_pickups
        or soak_sequences
        or has_eternal_venom
        or coiled_altar_sequences
        or wail_of_terror_interrupts
        or broodling_waves
        or fixation_violations
        or ghost_collisions
        or entombed_green_circles
        or entombed_big_soaks
        or entombed_helical_toxins_numbers
        or entombed_helical_toxins_collisions
        or entombed_protovenom_pairs
        or entombed_protovenom_eruptions
        or entombed_mark_violations
        or entombed_mark_extensions
        or entombed_mark_stack_caps
        or lost_explorers_mighty_thud
        or sszorak_mutilate
    )

    return {
        "roster": roster,
        "avoidable_hits": avoidable_hits,
        "avoidable_by_player": avoidable_by_player,
        "clean_players": clean_players,
        "dawn_crystal_violations": crystal_violations,
        "ulatek_egg_violations": egg_violations,
        "ulatek_caustic_waves_hits": caustic_waves_hits,
        "ulatek_venomous_heart_casts": venomous_heart_casts,
        "spectral_coils_soak_pairs": spectral_coils_pairs,
        "serpents_bite_soaks": serpents_bite,
        "grasping_fangs_timeline": grasping_fangs,
        "ulatek_egg_pickups": egg_pickups,
        "ulatek_egg_outside_pickups": egg_outside_pickups,
        "group_soak_sequences": soak_sequences,
        "group_soak_death_context": soak_death_context,
        "twin_fangs_font_soaks": font_soaks,
        "twin_fangs_broodling_waves": broodling_waves,
        "twin_fangs_visceral_burst_icon": visceral_burst_icon,
        "coiled_altar_soak_sequences": coiled_altar_sequences,
        "coiled_altar_soak_participation": coiled_altar_participation,
        "coiled_altar_soak_death_context": coiled_altar_death_context,
        "eternal_venom_violations": venom_violations_by_player,
        "eternal_venom_clean_players": venom_clean_players,
        "has_eternal_venom": has_eternal_venom,
        "caustic_globule_soak_waves": orb_soak_waves,
        "caustic_globule_set_stack_histories": orb_set_stack_histories,
        "caustic_globule_soak_totals": orb_soak_totals,
        "caustic_globule_soak_zero_players": orb_soak_zero_players,
        "caustic_globule_orb_explosions": orb_explosions,
        "eternal_venom_stack_cap_context": venom_stack_cap_context,
        "coiled_altar_mind_control_deaths": mind_control_deaths,
        "coiled_altar_mind_control_icon": mind_control_icon,
        "coiled_altar_deathguard_deaths": deathguard_deaths,
        "coiled_altar_gravebound_deaths": gravebound_deaths,
        "coiled_altar_wail_of_terror_interrupts": wail_of_terror_interrupts,
        "coiled_altar_unnerving_fixation_violations": fixation_violations,
        "coiled_altar_ghost_collisions": ghost_collisions,
        "coiled_altar_ghost_collision_deaths": ghost_collision_deaths,
        "coiled_altar_ghost_movers": ghost_movers,
        "entombed_sides": entombed_sides,
        "entombed_green_circle_soaks": entombed_green_circles,
        "entombed_big_soaks": entombed_big_soaks,
        "entombed_helical_toxins_numbers": entombed_helical_toxins_numbers,
        "entombed_helical_toxins_collisions": entombed_helical_toxins_collisions,
        "entombed_protovenom_pairs": entombed_protovenom_pairs,
        "entombed_protovenom_eruptions": entombed_protovenom_eruptions,
        "entombed_mark_violations": entombed_mark_violations,
        "entombed_mark_extensions": entombed_mark_extensions,
        "entombed_mark_stack_caps": entombed_mark_stack_caps,
        "lost_explorers_mighty_thud_soaks": lost_explorers_mighty_thud,
        "sszorak_mutilate_soaks": sszorak_mutilate,
        "has_mechanics": has_mechanics,
    }


async def _fight_view_context(
    fight: Fight, session: AsyncSession, max_deaths: int = 0
) -> dict:
    """_fight_mechanics_context's Avoidable/Mechanics-tab data, plus the Player tab's
    per-character ability timelines and the Overview tab's potion-usage/heal-absorb context.
    Computed live per request rather than stored on Fight.analysis: see
    bot/wcl_analysis.py:character_ability_timeline for why.

    max_deaths is forwarded to _fight_mechanics_context unchanged (see its own docstring) --
    this pull's Avoidable/Mechanics tabs and the Player tab's avoidable-hit list are all
    truncated together, since they share the exact same mechanics dict rather than each
    filtering independently.
    """
    mechanics = await _fight_mechanics_context(fight, session, max_deaths=max_deaths)
    raw = fight.raw_events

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
            **mechanics,
            "max_deaths": max_deaths,
            "character_data": {},
            "potion_usage": [],
            "position_windows": [],
            "ability_display_names": ability_display_names,
        }

    actors = actors_from_player_details(raw.player_details)
    actor_lookup = build_actor_lookup(actors)
    name_to_id = {info["name"]: actor_id for actor_id, info in actor_lookup.items()}

    tracked_abilities = await load_tracked_abilities(session)

    flagged = boss.flagged_abilities if boss else []
    position_windows = boss.position_windows if boss else []
    heal_absorb_flagged = [
        {"ability_id": a.ability_id, "name": a.name, "icon": a.icon}
        for a in flagged
        if a.kind == "heal_absorb"
    ]
    deaths_by_player = {d["player"]: d for d in fight.analysis.get("deaths", [])}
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
                h for h in mechanics["avoidable_hits"] if h["player"] == info["name"]
            ],
            "death": deaths_by_player.get(info["name"]),
        }

    # Eternal Venom's Fails/Total-soaks/stack-cap-death cards are identical in shape whether
    # they're summing many pulls or just this one -- reusing _aggregate_boss_summary with a
    # single-fight list, rather than a second copy of its grouping logic, is what keeps
    # fight.html's Mechanics tab and the report summary page's Eternal Venom section rendering
    # from the same macros (web/templates/logs/_venom_fails.html) and never drifting apart.
    # boss_pull_numbers is passed empty since fight.html never needs a "Pull N" link back to
    # the very page it's already on (see _venom_fails.html:stack_cap_cards' report_id=None).
    single_pull_summary = _aggregate_boss_summary([fight], [mechanics], {})

    return {
        **mechanics,
        "max_deaths": max_deaths,
        "wave_hit_totals": single_pull_summary["wave_hit_totals"],
        "orb_spawn_totals": single_pull_summary["orb_spawn_totals"],
        "untargeted_frontal_totals": single_pull_summary["untargeted_frontal_totals"],
        "beam_hit_totals": single_pull_summary["beam_hit_totals"],
        "group_soak_missed_totals": single_pull_summary["group_soak_missed_totals"],
        "eternal_venom_soak_totals": single_pull_summary["eternal_venom_soak_totals"],
        "eternal_venom_stack_cap_players": single_pull_summary[
            "eternal_venom_stack_cap_players"
        ],
        "character_data": character_data,
        "potion_usage": potion_usage,
        "position_windows": position_windows,
        "ability_display_names": ability_display_names,
    }


def _aggregate_boss_summary(
    fights: list[Fight],
    mechanics_list: list[dict],
    boss_pull_numbers: dict[int, int],
    ability_display_names: dict[int, str] | None = None,
) -> dict:
    """Aggregates one boss's _fight_mechanics_context output across every pull of it in a
    report, for the report-level per-boss summary page (/logs/{report_id}/summary) -- a raid
    night's total fails/misses/participation for that boss, not just one pull's. fights and
    mechanics_list are the same length and index-aligned (one _fight_mechanics_context call per
    fight); boss_pull_numbers is _boss_pull_numbers(all_fights) from the caller (keyed by
    Fight.id across the whole report, not just this boss), used to label individual stack-cap
    deaths/avoidable hits with the same boss-relative pull number shown elsewhere on this page.
    ability_display_names (ability_id -> officer-given name, see AbilityDisplayName) resolves
    each avoidable hit's name the same way fight.html's ability_link macro does for one pull.

    Every per-player total below is a plain running count across pulls, grouped and sorted
    most-first the same way each single-pull section already is (avoidable_by_player,
    venom_violations_by_player, etc. in _fight_mechanics_context) -- this only adds the
    across-pulls summation, not a new sort/grouping convention.

    Because the roll-up sums _fight_mechanics_context's already-truncated output, each mechanic
    inherits whatever max_deaths truncation that function applied to it: the Entombed Sentinels
    Mark violations grid is truncated (both Sentinels stack on the whole raid once it's wiping),
    while Unstable Miasma / green-circle / Mighty Thud / Mutilate soak grids are not (a missed
    required soak is a real mistake regardless of how many deaths preceded it).
    """
    ability_display_names = ability_display_names or {}
    roster_by_name: dict[str, dict] = {}
    for m in mechanics_list:
        for r in m["roster"]:
            roster_by_name.setdefault(r["name"], r)

    def _totals(key: str) -> list[dict]:
        counts: dict[str, dict] = {}
        for m in mechanics_list:
            for hit in m[key]:
                entry = counts.setdefault(
                    hit["player"],
                    {"player": hit["player"], "class": hit["class"], "count": 0},
                )
                entry["count"] += 1
        return sorted(counts.values(), key=lambda e: (-e["count"], e["player"]))

    dawn_crystal_totals = _totals("dawn_crystal_violations")
    ulatek_egg_totals = _totals("ulatek_egg_violations")

    # Each avoidable hit kept individually rather than just summed into a count -- grouped by
    # player so the template can render one expandable chip per player listing every hit by name
    # (its officer-given AbilityDisplayName if one's configured, else the raw WCL name), same
    # "what led to each" pattern as eternal_venom_stack_cap_players below. This is the Avoidable
    # damage section's only per-player breakdown (no separate summed-totals grid alongside it).
    avoidable_by_player_detail: dict[str, dict] = {}
    for fight, m in zip(fights, mechanics_list):
        for hit in m["avoidable_hits"]:
            e = avoidable_by_player_detail.setdefault(
                hit["player"],
                {"player": hit["player"], "class": hit["class"], "hits": []},
            )
            e["hits"].append(
                {
                    "pull_number": fight.pull_number,
                    "boss_pull_number": boss_pull_numbers.get(
                        fight.id, fight.pull_number
                    ),
                    "timestamp_ms": hit["timestamp_ms"],
                    "ability": ability_display_names.get(
                        hit["ability_id"], hit["ability"]
                    ),
                    "ability_id": hit["ability_id"],
                    "icon": hit["icon"],
                }
            )
    for e in avoidable_by_player_detail.values():
        e["hits"].sort(key=lambda h: (h["pull_number"], h["timestamp_ms"]))
    avoidable_by_player = sorted(
        avoidable_by_player_detail.values(),
        key=lambda e: (-len(e["hits"]), e["player"]),
    )
    avoidable_clean_players = [
        r
        for r in roster_by_name.values()
        if r["name"] not in avoidable_by_player_detail
    ]

    # Fails: a boss-wide "at a glance" set of cards, not scoped to one mechanic's own section
    # below -- Wave hits, Orb spawn, Untargeted add line, and Intermission beam are Eternal
    # Venom's individual-fail kinds (the same ones eternal_venom_fails_totals breaks down
    # together in detail further down; "unknown" is left to that breakdown), kept as separate
    # cards rather than one merged count since they're different mistakes with different fixes
    # (positioning, target awareness, dodging), not
    # interchangeable. Missed Soak is Group Soak's "missed all three" count -- a completely
    # separate, required-participation mechanic (every raider must soak one every time it
    # fires), not an avoidable hit, so it does not belong mixed into any of the Eternal Venom
    # cards (see group_soak_sequences' and eternal_venom_violations' own docstrings for the
    # distinction). Every card covers the full roster, including players at zero, so a clean
    # pull reads as confirmed-clean rather than merely unlisted.
    def _roster_complete_kind_totals(kind: str) -> list[dict]:
        counts: dict[str, int] = defaultdict(int)
        for m in mechanics_list:
            for group in m["eternal_venom_violations"]:
                counts[group["player"]] += group["kind_counts"].get(kind, 0)
        return sorted(
            (
                {
                    "player": r["name"],
                    "class": r["class"],
                    "count": counts.get(r["name"], 0),
                }
                for r in roster_by_name.values()
            ),
            key=lambda e: (-e["count"], e["player"]),
        )

    wave_hit_totals = _roster_complete_kind_totals("wave")
    orb_spawn_totals = _roster_complete_kind_totals("orb_spawn")
    untargeted_frontal_totals = _roster_complete_kind_totals("untargeted_frontal")
    beam_hit_totals = _roster_complete_kind_totals("beam_hit")

    group_soak_missed_counts: dict[str, int] = defaultdict(int)
    # Which wave number (1/2/3) each player actually soaked, per occurrence -- a rotation-
    # consistency check: a player who's always Soak 1 and never Soak 2/3 might be stuck on a
    # static assignment rather than a real rotation. Counter per player rather than a running
    # total, since the point is the split across waves, not just how many times they soaked.
    group_soak_wave_counts: dict[str, Counter] = defaultdict(Counter)
    has_group_soak = False
    for m in mechanics_list:
        for seq in m["group_soak_sequences"]:
            has_group_soak = True
            for wave in seq["waves"]:
                for p in wave["soaked"]:
                    group_soak_wave_counts[p["player"]][wave["wave_number"]] += 1
            for p in seq["missed_entirely"]:
                group_soak_missed_counts[p["player"]] += 1
    group_soak_missed_totals = sorted(
        (
            {
                "player": r["name"],
                "class": r["class"],
                "count": group_soak_missed_counts.get(r["name"], 0),
            }
            for r in roster_by_name.values()
        ),
        key=lambda e: (-e["count"], e["player"]),
    )

    def _majority_wave(wave_counts: Counter) -> int:
        """The wave number (1/2/3) this player soaked most -- ties broken toward the lower
        wave number. 4 (sorts after every real wave) for a player who only ever missed, never
        soaked at all.
        """
        if not wave_counts:
            return 4
        return max(wave_counts.items(), key=lambda kv: (kv[1], -kv[0]))[0]

    group_soak_wave_totals = sorted(
        (
            {
                "player": r["name"],
                "class": r["class"],
                "wave_counts": group_soak_wave_counts.get(r["name"], Counter()),
                "missed": group_soak_missed_counts.get(r["name"], 0),
            }
            for r in roster_by_name.values()
            if r["name"] in group_soak_wave_counts
            or r["name"] in group_soak_missed_counts
        ),
        # Grouped by which wave each player soaked most (1/2/3, missed-only last), so a scan
        # down the grid reads as three blocks of "these players are the Soak 1 crowd", etc. --
        # the rotation-consistency check this section exists for. Within a wave, most-soaked
        # first, then by name.
        key=lambda e: (
            _majority_wave(e["wave_counts"]),
            -max(e["wave_counts"].values(), default=0),
            e["player"],
        ),
    )

    # Spectral Coils tail soaks: per player, how many pairs they were flagged as soaking
    # neither slam, summed across the report's pulls. Same most-first totals-grid shape as
    # group_soak_missed_totals above.
    spectral_coils_missed_counts: dict[str, int] = defaultdict(int)
    has_spectral_coils = False
    for m in mechanics_list:
        for pair in m["spectral_coils_soak_pairs"]:
            has_spectral_coils = True
            for p in pair["missed"]:
                spectral_coils_missed_counts[p["player"]] += 1

    spectral_coils_missed_totals = sorted(
        (
            {
                "player": r["name"],
                "class": r["class"],
                "count": spectral_coils_missed_counts.get(r["name"], 0),
            }
            for r in roster_by_name.values()
        ),
        key=lambda e: (-e["count"], e["player"]),
    )

    # Serpent's Bite leech soaks: per player, how many occurrences they were alive for but took
    # no leech tick at all, summed across the report's pulls. Same most-first totals-grid shape
    # as spectral_coils_missed_totals above.
    serpents_bite_missed_counts: dict[str, int] = defaultdict(int)
    has_serpents_bite = False
    for m in mechanics_list:
        for occ in m["serpents_bite_soaks"]:
            has_serpents_bite = True
            for p in occ["not_soaked"]:
                serpents_bite_missed_counts[p["player"]] += 1

    serpents_bite_missed_totals = sorted(
        (
            {
                "player": r["name"],
                "class": r["class"],
                "count": serpents_bite_missed_counts.get(r["name"], 0),
            }
            for r in roster_by_name.values()
        ),
        key=lambda e: (-e["count"], e["player"]),
    )

    # Ula'tek eggs: an everyone-helps contribution count, split into intermission (summed
    # across every team of every wave) and outside-intermission pickups, each summed across the
    # report's pulls. `count` is pickups; `deposits` the completed carry cycles. Roster-complete
    # and most-pickups-first, same totals-grid shape as the sections above.
    egg_intermission_counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    egg_outside_counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    has_ulatek_eggs = False
    for m in mechanics_list:
        for occ in m["ulatek_egg_pickups"]:
            has_ulatek_eggs = True
            for team in occ["teams"]:
                for c in team["carriers"]:
                    egg_intermission_counts[c["player"]][0] += c["pickups"]
                    egg_intermission_counts[c["player"]][1] += c["deposits"]
        for c in m["ulatek_egg_outside_pickups"]:
            has_ulatek_eggs = True
            egg_outside_counts[c["player"]][0] += c["pickups"]
            egg_outside_counts[c["player"]][1] += c["deposits"]

    def _egg_totals(counts: dict[str, list[int]]) -> list[dict]:
        return sorted(
            (
                {
                    "player": r["name"],
                    "class": r["class"],
                    "count": counts.get(r["name"], (0, 0))[0],
                    "deposits": counts.get(r["name"], (0, 0))[1],
                }
                for r in roster_by_name.values()
            ),
            key=lambda e: (-e["count"], e["player"]),
        )

    ulatek_egg_intermission_totals = _egg_totals(egg_intermission_counts)
    ulatek_egg_outside_totals = _egg_totals(egg_outside_counts)

    # Eternal Venom: a raid-wide orb-explosion occurrence count (not attributed to any one
    # player -- an explosion hits everyone alive at once, so per-player counts here would just
    # track who lived longest, not who erred), soak participation summed across pulls, and
    # every individual stack-cap death (not summed -- see
    # eternal_venom_stack_cap_deaths_context's docstring for what each death's own
    # fails/explosions/missed-soaks breakdown means), grouped by player for display. Individual
    # fails by kind are the Fails section's Wave hits/Untargeted add line/Intermission beam
    # cards above, not repeated here.
    orb_explosion_occurrences = sum(
        len(m["caustic_globule_orb_explosions"]) for m in mechanics_list
    )

    # Total Caustic Globule orbs soaked per player, roster-complete like the Fails cards --
    # participation rate (waves soaked / waves alive for) turned out not to be a useful stat
    # even on a single pull, so this summary just shows the raw soak count instead.
    soak_counts: dict[str, int] = defaultdict(int)
    for m in mechanics_list:
        for t in m["caustic_globule_soak_totals"]:
            soak_counts[t["player"]] += t["count"]
    eternal_venom_soak_totals = sorted(
        (
            {
                "player": r["name"],
                "class": r["class"],
                "count": soak_counts.get(r["name"], 0),
            }
            for r in roster_by_name.values()
        ),
        key=lambda e: (-e["count"], e["player"]),
    )

    # Each stack-cap death kept individually (not summed) -- grouped by player so the template
    # can render one expandable section per player listing every death and its own
    # fails/orb-explosions/missed-soaks breakdown, rather than one blended total that hides
    # whether a player's deaths shared the same cause or each had a different story.
    stack_cap_by_player: dict[str, dict] = {}
    for fight, m in zip(fights, mechanics_list):
        for timestamp_ms, ctx in m["eternal_venom_stack_cap_context"].items():
            e = stack_cap_by_player.setdefault(
                ctx["player"],
                {"player": ctx["player"], "class": ctx["class"], "deaths": []},
            )
            e["deaths"].append(
                {
                    "pull_number": fight.pull_number,
                    "boss_pull_number": boss_pull_numbers.get(
                        fight.id, fight.pull_number
                    ),
                    "timestamp_ms": timestamp_ms,
                    "fails_by_kind": ctx["fails_by_kind"],
                    "orb_explosions": ctx["orb_explosions"],
                    "missed_soaks": ctx["missed_soaks"],
                }
            )
    for e in stack_cap_by_player.values():
        e["deaths"].sort(key=lambda d: (d["pull_number"], d["timestamp_ms"]))
    eternal_venom_stack_cap_players = sorted(
        stack_cap_by_player.values(), key=lambda e: (-len(e["deaths"]), e["player"])
    )

    def _roster_complete_totals(counts: dict[str, int]) -> list[dict]:
        return sorted(
            (
                {
                    "player": r["name"],
                    "class": r["class"],
                    "count": counts.get(r["name"], 0),
                }
                for r in roster_by_name.values()
            ),
            key=lambda e: (-e["count"], e["player"]),
        )

    # Entombed Sentinels. Mark violations are a per-player running sum of wrong-Mark stacks
    # (already a count per player per pull); Unstable Miasma is a missed-a-required-soak
    # occurrence count, same shape as Spectral Coils above; Toxic Droplets (green circles) is an
    # everyone-helps contribution total, same shape as the egg pickups. Mark violations inherit
    # _fight_mechanics_context's max_deaths truncation (the only Entombed mechanic that does --
    # see the router comment where it's computed); the other two run untruncated there, since a
    # missed soak is a real mistake no matter how many deaths came before it.
    has_entombed = any(
        m["entombed_sides"]["left_players"] or m["entombed_sides"]["right_players"]
        for m in mechanics_list
    )
    mark_violation_counts: dict[str, int] = defaultdict(int)
    # Peak, not a running sum: the headline number is the worst single carried stack a player
    # reached on any pull, so pulls take a max rather than adding up.
    mark_extension_peaks: dict[str, int] = defaultdict(int)
    # Also a per-pull max: how far over the phase cap the player's Mark went at its worst.
    mark_stack_cap_worst_over: dict[str, int] = defaultdict(int)
    big_soak_missed_counts: dict[str, int] = defaultdict(int)
    green_circle_counts: dict[str, int] = defaultdict(int)
    for m in mechanics_list:
        for p in m["entombed_mark_violations"]:
            mark_violation_counts[p["player"]] += p["wrong_stacks"]
        for p in m["entombed_mark_extensions"]:
            mark_extension_peaks[p["player"]] = max(
                mark_extension_peaks[p["player"]], p["peak_carried_stack"]
            )
        for p in m["entombed_mark_stack_caps"]:
            mark_stack_cap_worst_over[p["player"]] = max(
                mark_stack_cap_worst_over[p["player"]], p["worst_over"]
            )
        for occ in m["entombed_big_soaks"]:
            for p in occ["missed"]:
                big_soak_missed_counts[p["player"]] += 1
        for p in m["entombed_green_circle_soaks"]:
            green_circle_counts[p["player"]] += p["soaked"]
    entombed_mark_violation_totals = _roster_complete_totals(mark_violation_counts)
    entombed_mark_extension_peak_totals = _roster_complete_totals(mark_extension_peaks)
    entombed_mark_stack_cap_totals = _roster_complete_totals(mark_stack_cap_worst_over)
    entombed_big_soak_missed_totals = _roster_complete_totals(big_soak_missed_counts)
    entombed_green_circle_totals = _roster_complete_totals(green_circle_counts)

    # The Lost Explorers' Mighty Thud and Sszorak's Mutilate: both missed-a-required-soak
    # occurrence counts (Mighty Thud per wave, Mutilate per two-wave occurrence), same shape and
    # untruncated reasoning as Unstable Miasma above.
    has_mighty_thud = any(m["lost_explorers_mighty_thud_soaks"] for m in mechanics_list)
    has_mutilate = any(m["sszorak_mutilate_soaks"] for m in mechanics_list)
    mighty_thud_missed_counts: dict[str, int] = defaultdict(int)
    mutilate_missed_counts: dict[str, int] = defaultdict(int)
    for m in mechanics_list:
        for occ in m["lost_explorers_mighty_thud_soaks"]:
            for wave in occ["waves"]:
                for p in wave["missed"]:
                    mighty_thud_missed_counts[p["player"]] += 1
        for occ in m["sszorak_mutilate_soaks"]:
            for p in occ["missed_entirely"]:
                mutilate_missed_counts[p["player"]] += 1
    lost_explorers_mighty_thud_missed_totals = _roster_complete_totals(
        mighty_thud_missed_counts
    )
    sszorak_mutilate_missed_totals = _roster_complete_totals(mutilate_missed_counts)

    has_eternal_venom = any(m["has_eternal_venom"] for m in mechanics_list)
    kill_count = sum(1 for f in fights if f.kill)

    return {
        "roster": sorted(roster_by_name.values(), key=lambda r: r["name"]),
        "pull_count": len(fights),
        "kill_count": kill_count,
        "wipe_count": len(fights) - kill_count,
        "avoidable_by_player": avoidable_by_player,
        "avoidable_clean_players": avoidable_clean_players,
        "dawn_crystal_totals": dawn_crystal_totals,
        "ulatek_egg_totals": ulatek_egg_totals,
        "has_group_soak": has_group_soak,
        "wave_hit_totals": wave_hit_totals,
        "orb_spawn_totals": orb_spawn_totals,
        "untargeted_frontal_totals": untargeted_frontal_totals,
        "beam_hit_totals": beam_hit_totals,
        "group_soak_missed_totals": group_soak_missed_totals,
        "group_soak_wave_totals": group_soak_wave_totals,
        "has_spectral_coils": has_spectral_coils,
        "spectral_coils_missed_totals": spectral_coils_missed_totals,
        "has_serpents_bite": has_serpents_bite,
        "serpents_bite_missed_totals": serpents_bite_missed_totals,
        "has_ulatek_eggs": has_ulatek_eggs,
        "ulatek_egg_intermission_totals": ulatek_egg_intermission_totals,
        "ulatek_egg_outside_totals": ulatek_egg_outside_totals,
        "has_eternal_venom": has_eternal_venom,
        "eternal_venom_orb_explosion_occurrences": orb_explosion_occurrences,
        "eternal_venom_soak_totals": eternal_venom_soak_totals,
        "eternal_venom_stack_cap_players": eternal_venom_stack_cap_players,
        "has_entombed": has_entombed,
        "entombed_mark_violation_totals": entombed_mark_violation_totals,
        "entombed_mark_extension_peak_totals": entombed_mark_extension_peak_totals,
        "entombed_mark_stack_cap_totals": entombed_mark_stack_cap_totals,
        "entombed_big_soak_missed_totals": entombed_big_soak_missed_totals,
        "entombed_green_circle_totals": entombed_green_circle_totals,
        "has_mighty_thud": has_mighty_thud,
        "lost_explorers_mighty_thud_missed_totals": lost_explorers_mighty_thud_missed_totals,
        "has_mutilate": has_mutilate,
        "sszorak_mutilate_missed_totals": sszorak_mutilate_missed_totals,
        "has_mechanics_summary": bool(
            dawn_crystal_totals
            or ulatek_egg_totals
            or has_group_soak
            or has_spectral_coils
            or has_serpents_bite
            or has_ulatek_eggs
            or has_eternal_venom
            or has_entombed
            or has_mighty_thud
            or has_mutilate
        ),
    }


# Mirrors the class-color map `{% set %}` at the top of web/templates/base.html -- duplicated
# here (rather than the fragment template extending base.html, which would pull in the page
# chrome we don't want in a fetched fragment) because /summary/data's fragment template renders
# standalone, the same way _venom_fails.html's macros already take class_colors as an explicit
# parameter instead of relying on base.html's template-scope `{% set %}`. Keep in sync with
# base.html by hand if the class roster or colors ever change.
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


@router.get("/{report_id}/summary", response_class=HTMLResponse)
async def report_boss_summary(
    request: Request,
    report_id: int,
    max_deaths: int = 3,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    """Instant shell for the per-boss report summary: just enough to render the page and its
    breadcrumb, with the actual per-boss aggregation (see _aggregate_boss_summary) fetched by
    the page's own JS from report_boss_summary_data behind a spinner. Split out because a
    ~40-pull report's raw event data alone (already column-scoped, see that route's docstring)
    takes over a second to load before _aggregate_boss_summary even runs -- blocking the whole
    page on it made every report feel sluggish to open, whereas painting the shell immediately
    and revealing the summary once it's ready reads as fast even though the total work is the
    same.

    `max_deaths` is forwarded to report_boss_summary_data unchanged as real, bookmarkable GET
    state (see that route's docstring for what it does).
    """
    report = await session.scalar(
        select(WarcraftLogsReport).where(WarcraftLogsReport.id == report_id)
    )
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")

    context = {
        "request": request,
        "user": user,
        "report": report,
        "max_deaths": max_deaths,
    }
    return templates.TemplateResponse(request, "logs/report_summary.html", context)


@router.get("/{report_id}/summary/data", response_class=HTMLResponse)
async def report_boss_summary_data(
    request: Request,
    report_id: int,
    max_deaths: int = 3,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    """Every pull of every boss+difficulty in this report, aggregated per boss+difficulty (see
    _aggregate_boss_summary) into its own tab -- a raid night's totals rather than one pull's.
    Fetched by report_boss_summary's page JS and rendered into that page's spinner placeholder;
    not linked to directly.

    `max_deaths` > 0 truncates each pull to whatever happened at or before its max_deaths-th
    death (see _fight_mechanics_context's own param of the same name), since a pull still going
    after that many raiders are down is usually already being called and the flailing that
    follows isn't a real assignment/execution mistake worth counting. Defaults to 3 -- the
    common "we're calling it" point on a typical roster -- rather than 0 (count everything):
    explicitly pass max_deaths=0 to disable filtering rather than merely omitting the param.
    """
    # raw_events skips the columns _fight_mechanics_context never reads but which can be large
    # (see _boss_consistency_context's docstring above: raw casts alone took 3-4s to load for a
    # 234-pull boss), and this route can easily eager-load 20+ pulls' worth in one request.
    # This is a deny-list, not the allow-list it used to be: a column newly read by
    # _fight_mechanics_context then loads by default rather than silently lazy-loading here and
    # raising MissingGreenlet on the async session. Only defer a column below once it is both
    # known-large and confirmed unused by _fight_mechanics_context -- the one exception is
    # `casts`, which that function reads only for the Ula'tek burn section and only when
    # include_cast_analysis is True; this route passes False, so deferring it stays safe.
    report = await session.scalar(
        select(WarcraftLogsReport)
        .where(WarcraftLogsReport.id == report_id)
        .options(
            selectinload(WarcraftLogsReport.fights)
            .selectinload(Fight.raw_events)
            .options(
                defer(FightRawEvents.casts),
                defer(FightRawEvents.buffs),
                defer(FightRawEvents.healing),
                defer(FightRawEvents.buff_tables),
                defer(FightRawEvents.damage_ability_names),
                defer(FightRawEvents.debuff_ability_names),
                defer(FightRawEvents.death_only_ability_names),
                defer(FightRawEvents.boss_cast_ability_names),
            )
        )
    )
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")

    all_fights = sorted(report.fights, key=lambda f: f.pull_number)
    context = {
        "request": request,
        "report": report,
        "max_deaths": max_deaths,
        "groups": [],
        "class_colors": CLASS_COLORS,
    }
    if not all_fights:
        return templates.TemplateResponse(
            request, "logs/_report_summary_content.html", context
        )

    boss_pull_numbers = _boss_pull_numbers(all_fights)

    # Grouped by (boss, difficulty) rather than boss alone: a night that re-clears something on
    # Heroic then progresses it on Mythic shouldn't blend those totals into one tab.
    fights_by_group: dict[tuple[str, str], list[Fight]] = defaultdict(list)
    group_order: list[tuple[str, str]] = []
    for f in all_fights:
        key = (f.boss_name.lower(), f.difficulty)
        if key not in fights_by_group:
            group_order.append(key)
        fights_by_group[key].append(f)

    groups = []
    for lower_name, difficulty in group_order:
        group_fights = fights_by_group[(lower_name, difficulty)]
        # Looked up once per boss+difficulty rather than left to _fight_mechanics_context's own
        # per-pull query: every pull in group_fights shares the same Boss row, and a report can
        # easily have 20+ pulls, so this alone cuts the query count roughly in half.
        boss = await session.scalar(
            select(Boss)
            .where(func.lower(Boss.name) == lower_name)
            .options(
                selectinload(Boss.flagged_abilities),
                selectinload(Boss.ability_display_names),
            )
        )
        ability_display_names = {
            entry.ability_id: entry.display_name
            for entry in (boss.ability_display_names if boss else [])
        }
        mechanics_list = [
            await _fight_mechanics_context(
                f,
                session,
                max_deaths=max_deaths,
                boss=boss,
                include_cast_analysis=False,
            )
            for f in group_fights
        ]
        slug = re.sub(r"[^a-z0-9]+", "-", f"{lower_name}-{difficulty}".lower()).strip(
            "-"
        )
        groups.append(
            {
                "slug": slug,
                "boss_name": group_fights[0].boss_name,
                "difficulty": difficulty,
                "fights": group_fights,
                "boss_pull_numbers": boss_pull_numbers,
                **_aggregate_boss_summary(
                    group_fights,
                    mechanics_list,
                    boss_pull_numbers,
                    ability_display_names,
                ),
            }
        )

    context["groups"] = groups
    return templates.TemplateResponse(
        request, "logs/_report_summary_content.html", context
    )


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
        request,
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
        request,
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
        request,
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


async def _render_fight_page(
    request: Request,
    user: dict,
    session: AsyncSession,
    fight: Fight,
    max_deaths: int,
    *,
    is_latest_route: bool,
) -> HTMLResponse:
    """Full pull page, shared by latest_pull and fight_detail so /latest renders exactly what
    /fights/{pull_number} does for the same pull (per-boss pull number, phase badge, prev/next).
    `fight` must have raw_events and report eager-loaded."""
    latest_pull_number = await session.scalar(
        select(func.max(Fight.pull_number)).where(Fight.report_id == fight.report_id)
    )
    all_fights = list(
        await session.scalars(select(Fight).where(Fight.report_id == fight.report_id))
    )
    pull_number = fight.pull_number
    return templates.TemplateResponse(
        request,
        "logs/fight.html",
        {
            "user": user,
            "class_colors": CLASS_COLORS,
            "fight": fight,
            "latest_pull_number": latest_pull_number,
            "is_latest_route": is_latest_route,
            "boss_pull_number": _boss_pull_numbers(all_fights)[fight.id],
            "phase_transitions": await _fight_phase_transitions(
                fight, fight.report.report_code
            ),
            "prev_pull_number": pull_number - 1 if pull_number > 1 else None,
            "next_pull_number": pull_number + 1
            if pull_number < latest_pull_number
            else None,
            "max_deaths": max_deaths,
            **(await _fight_view_context(fight, session, max_deaths=max_deaths)),
        },
    )


@router.get("/{report_id}/latest", response_class=HTMLResponse)
async def latest_pull(
    request: Request,
    report_id: int,
    max_deaths: int = 3,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    """Renders this report's most recently ingested pull at a fixed URL (rather than
    redirecting to /fights/{pull_number}) so refreshing the same page during raid always
    shows whatever's newest, instead of getting stuck on the pull that was latest when the
    link was first clicked.

    max_deaths defaults to 3, same as the report summary page's filter (see
    report_boss_summary) and for the same reason -- see _fight_mechanics_context's docstring.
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
    return await _render_fight_page(
        request, user, session, fight, max_deaths, is_latest_route=True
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
        request,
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
    await delete_fights(session, fight_ids)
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
    max_deaths: int = 3,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    """max_deaths defaults to 3, same as the report summary page's filter (see
    report_boss_summary) and for the same reason -- see _fight_mechanics_context's docstring.
    """
    fight = await session.scalar(
        select(Fight)
        .where(Fight.pull_number == pull_number, Fight.report_id == report_id)
        .options(selectinload(Fight.raw_events), selectinload(Fight.report))
    )
    if fight is None:
        raise HTTPException(status_code=404, detail="Fight not found")
    return await _render_fight_page(
        request, user, session, fight, max_deaths, is_latest_route=False
    )


_LAZY_FIGHT_TABS = ("details", "player", "defensives", "avoidable", "mechanics")
_DEFENSIVE_ROLE_GROUPS = (("tanks", "Tanks"), ("healers", "Healers"), ("dps", "DPS"))
_DEFENSIVE_KINDS = ("defensive", "external")
TETHER_DEFENSIVE_WINDOW_MS = 10_000


def _defensive_groups(
    player_details: dict | list, character_data: dict[int, dict]
) -> list[dict]:
    """The Defensives tab's rows: each WCL role bucket (empty ones dropped) with its players
    sorted by name, each carrying only their defensive/external presses from the Player tab's
    `character_data` timeline, plus their death time (None if they survived).
    """
    if not isinstance(player_details, dict):
        return []
    actor_lookup = build_actor_lookup(actors_from_player_details(player_details))
    groups = []
    for role_key, label in _DEFENSIVE_ROLE_GROUPS:
        players = []
        for player in sorted(player_details.get(role_key, []), key=lambda p: p["name"]):
            cdata = character_data.get(player["id"], {})
            death = cdata.get("death")
            players.append(
                {
                    "name": player["name"],
                    "class": actor_lookup[player["id"]]["class"],
                    "presses": [
                        item
                        for item in cdata.get("timeline", [])
                        if item["kind"] in _DEFENSIVE_KINDS
                    ],
                    "death_ms": death["timestamp_ms"] if death else None,
                }
            )
        if players:
            groups.append({"label": label, "players": players})
    return groups


def _tether_defensive_windows(
    grasping_fangs: list[dict], defensive_groups: list[dict]
) -> list[dict]:
    """One Defensives-tab section per Grasping Fangs occurrence with at least one break (see
    grasping_fangs_timeline): `defensive_groups` with each player's presses cut down to
    TETHER_DEFENSIVE_WINDOW_MS before the first break through that long after the last, and
    `tethered` set on whoever held a tether that occurrence.
    """
    windows = []
    for occ in grasping_fangs:
        break_times = [s["timestamp_ms"] for b in occ["batches"] for s in b["snaps"]]
        if not break_times:
            continue
        start = max(0, min(break_times) - TETHER_DEFENSIVE_WINDOW_MS)
        end = max(break_times) + TETHER_DEFENSIVE_WINDOW_MS
        tethered = {m["player"] for side in occ["sides"] for m in side["players"]}
        groups = [
            {
                "label": group["label"],
                "players": [
                    {
                        **player,
                        "tethered": player["name"] in tethered,
                        "presses": [
                            item
                            for item in player["presses"]
                            if start <= item["timestamp_ms"] <= end
                        ],
                    }
                    for player in group["players"]
                ],
            }
            for group in defensive_groups
        ]
        windows.append(
            {
                "occurrence": occ["occurrence"],
                "first_break_ms": min(break_times),
                "last_break_ms": max(break_times),
                "break_count": len(break_times),
                "start_ms": start,
                "end_ms": end,
                "groups": groups,
            }
        )
    return windows


@router.get("/{report_id}/fights/{pull_number}/tab/{tab}", response_class=HTMLResponse)
async def fight_tab(
    request: Request,
    report_id: int,
    pull_number: int,
    tab: str,
    max_deaths: int = 3,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    """Lazy-loaded body of one heavy tab (Details/Player/Defensives/Avoidable/Mechanics) on the
    pull page.

    fight.html renders only the Summary tab plus stubs; the browser fetches each other tab's
    fragment on first open, the same pattern the Buffs and Positions tabs already use. A heavy
    progression pull that rendered every tab eagerly was ~116k DOM nodes and hung Chrome on the
    tab switch. max_deaths matches fight_detail's default and is forwarded to
    _fight_view_context unchanged (it truncates the Details/Avoidable/Mechanics content).
    """
    if tab not in _LAZY_FIGHT_TABS:
        raise HTTPException(status_code=404, detail="Unknown tab")
    fight = await session.scalar(
        select(Fight)
        .where(Fight.pull_number == pull_number, Fight.report_id == report_id)
        .options(selectinload(Fight.raw_events), selectinload(Fight.report))
    )
    if fight is None:
        raise HTTPException(status_code=404, detail="Fight not found")
    context = await _fight_view_context(fight, session, max_deaths=max_deaths)
    if tab == "defensives":
        context["defensive_groups"] = (
            _defensive_groups(
                fight.raw_events.player_details, context["character_data"]
            )
            if fight.raw_events
            else []
        )
        context["tether_windows"] = _tether_defensive_windows(
            context["grasping_fangs_timeline"], context["defensive_groups"]
        )
    return templates.TemplateResponse(
        request,
        f"logs/_fight_tab_{tab}.html",
        {
            "request": request,
            "class_colors": CLASS_COLORS,
            "fight": fight,
            **context,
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
        request,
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
        request,
        "logs/_positions.html",
        {
            "request": request,
            "user": user,
            "window": window,
            "capture": capture,
            "samples_json": json.dumps(capture.samples) if capture else None,
        },
    )
