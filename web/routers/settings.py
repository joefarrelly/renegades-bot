"""/settings/ -- officer configuration, tabbed client-side: Raid Setup, Mounts, Logs, Loot and
Vault. All of it is open to any officer (`require_officer`), not super-admin only.

Raid Setup tab
--------------
A single page with three nested collapsible levels -- Expansion -> Season -> Raid -- ending in the
boss list. Expansion, Season and Raid are each added manually via their own "Add ..." form;
Blizzard-journal-driven import was removed entirely (redundant with manual entry, which also lets
officers add a raid ahead of Blizzard's own API being updated for it).

An expansion's `slug` and a raid's `slug` are typed manually (a raid's is live-slugified
client-side from its Name into a readonly field, see the JS in
`web/templates/settings/index.html`); a season's `slug` is auto-generated the same way, unique per
expansion rather than globally (see `Season.slug`). `Expansion.blizzard_expansion_id` is a
nullable, currently-unused column kept only so a future re-import could look an expansion back up
by Blizzard's own journal id.

Each level uses the same inline view/edit-mode toggle pattern (`toggleEdit(nodeId)`, shared with
`RequiredBuffGroup` etc.) rather than a modal, and each collapsible level's open/closed state
persists across page loads via `localStorage` (`settings-open-<nodeId>`, `setNodeOpenState` in
index.html) rather than a URL fragment -- deliberate, since `data-fetch` ajax redirects always
strip URL fragments per the Fetch spec, and reaching a nested item already requires its ancestors
to be recorded open.

A `Season` requires `preseason_start_date`/`season_start_date`, with no `end_date` field on Add:
`create_season` auto-sets whichever prior season in that expansion is still open (`end_date IS
NULL`) to this one's `preseason_start_date`, behind an `openConfirm` prompt naming that season.
`end_date` remains directly editable on an existing season for manual correction. The
"Live"/"Ended" label next to each season is not a bare `end_date IS NULL` check (that field gets
set to the *next* season's future preseason start the moment it's created, well before that date
arrives): it compares each season's id against `shared/season_resolution.py:current_season()`'s
real result instead, so the season that's actually live keeps showing "Live" right up until that
boundary passes. A `Season` must exist before any raid can be added under it, since a raid's Add
form is a `season_id` dropdown of that expansion's seasons, not free text. Deleting an expansion
cascades to its raids/bosses. Each season's raid list has its own drag-to-reorder group
(`.tiers-list`, scoped per season, posting to `POST /settings/tiers/reorder`).

There is no separate `/settings/expansions/{id}` page or `tiers.html` template: the boss edit page
(breadcrumbed `Raid Setup > {expansion} > {raid} > {boss}`, linking back via
`/settings/#tier-{id}`) is the only page linked away from Raid Setup.

Boss edit page
--------------
Two `BossFlaggedAbility` CRUD sections -- Avoidable Abilities (search-as-you-type against that
boss's own ingested `DamageTaken` events, plus `Debuffs` for visibility -- see
`_search_boss_ability_names`'s `include_debuffs`) and Heal Absorb Debuffs (same pattern, against
`Debuffs` only) -- plus an Ability Display Names section (same search, reusing the Avoidable
Abilities search endpoint so damage-, debuff-, and cast-only abilities are all nameable -- the
display-name search alone also unions in `boss_cast_ability_names`, see
`_search_boss_ability_names`'s `include_boss_casts`, so a "boss timer" ability with no
damage/debuff footprint at all can still be renamed; picking a search result fills a hidden
ability_id field, then an officer types the display name and submits). All three searches exclude ability ids already added for that boss (matched by id, not
name, same reasoning as `BossFlaggedAbility`) so re-searching doesn't keep surfacing an
already-flagged/already-named ability; the display-name search passes `for_display_names=1` on the
shared endpoint so it excludes against `ability_display_names` instead of `boss_flagged_abilities`
(see `search_avoidable_abilities`). Once named, an ability's `AbilityDisplayName` is also shown in
place of its raw WCL name in the Avoidable Abilities/Heal Absorb Debuffs sections and their search
results (see `_apply_display_names`).

A Map Images section uploads raw/uncropped `BossMapImage`s (no pre-cropping needed; delete is
blocked while any position window still uses the image).

A Position Windows section has an "Add" form at the top creating a `BossPositionWindow` (label,
start/end phase picked from a dropdown populated server-side from `Boss.example_phases`, offsets
in seconds, a thumbnail picker for one of the boss's uploaded map images or none). Each existing
window is a row (drag handle, thumbnail or "No image", label, phase range,
"Calibrated"/"Not calibrated") expanding its own edit panel inline on click: an accordion, not a
modal, since a modal's own scroll container fought with the calibration image's scroll-to-zoom
handler (scrolling the modal past the image accidentally zoomed the map). Only one panel is open
at a time. The rows drag-to-reorder (`.position-window-item` grip handle, `POST
/settings/position-windows/reorder`, same pattern as `.tiers-list`/`.bosses-list`), writing
`BossPositionWindow.sort_order`, which orders both this list and /logs/'s Positions tab.

Each panel is one `<form>` with a single Save button covering the same basic fields as Add, plus
-- once a map image is selected -- a calibration section
(`GET /settings/position-windows/{id}/calibration-sample`, lazily fetched when that panel is
expanded -- cached after the first fetch that finds a captured pull, but re-fetched on each open
until then so a capture created later, e.g. by opening that pull's Positions tab in /logs/, is
picked up without a full reload) rendered inside the same form: a drag-to-pan/scroll-to-zoom SVG
replay against the most recently ingested pull that reached that window, with zoom/offset/bounding-box each also
exposed as a paired slider + exact-value number input (kept in sync, sliders auto-widening if a
typed value falls outside their range so pasting an exact value copied from another environment's
calibration always works, making the number input authoritative). All of it posts together with
the basic fields in one request to `POST /settings/position-windows/{id}/edit`.

Zoom/offset need only a map image. The bounding-box fields are always shown once a map image is
selected, even with no captured pull yet (e.g. to type in values copied from another environment
ahead of the first pull), but stay nameless in the DOM -- so the browser omits them from the
submitted form -- until an officer actually edits one, so leaving them untouched and saving other
fields never overwrites an uncalibrated window with a degenerate all-zero box. Bounding-box values
are rounded to whole numbers in the UI (WCL's raw coordinate units run into the thousands, where
sub-1 precision is noise) without affecting the precision used to redraw a real capture's dots.

The preview map (capped at `max-w-sm` so it doesn't stretch full page width) sits to the left with
its Play/scrub controls underneath, and the framing/bounding-box sliders to its right; dots are
labeled with the player's name (and the boss's), styled to match the real playback view in /logs/
(class-colored text offset beside the dot) minus that view's hover-to-highlight, which isn't
useful on a static preview. "Save" persists; "Reset" restores the panel's fields to their
last-saved values without closing it, and "Cancel" does the same then closes -- both needed
because the calibration fields are populated by JS after a lazy fetch rather than a rendered HTML
`value` attribute, so a plain `form.reset()` alone would blank them instead of restoring them. A
"Reset box (auto-derive from next pull)" action sits below the form once a window has a bounding
box, clearing it so the next viewed pull re-derives one from scratch: distinct from the manual
sliders, which are for when the correct numbers are already known. Duplicate/Delete stay as
row-level actions.

Mounts tab
----------
Plain CRUD for standalone mounts (see `Mount.order` for how ordering is edited here).

Logs tab
--------
CRUD for `TrackedAbility` (both universal consumables and per-class cooldowns, including
`interrupt`/`dispel`). A search box queries ability names already seen in our own ingested logs
rather than requiring exact WCL spelling, and a "browse casts by class" picker lists everything a
given class has actually cast in our logs that isn't tracked yet, for classifying without knowing
WCL's exact ability names up front: tick several results, set a per-ability cooldown next to each,
and bulk-add them under one shared class/kind via `POST /settings/tracked-abilities/bulk` instead
of submitting the single-add form once per ability (a blank cooldown is left unset, same as
clearing the field on a manual add).

"Import cooldowns from addon export" uploads a WoW addon SavedVariables file
(`bot/tracked_abilities.py:parse_cooldown_export`, format documented in `addon/README.md`), stores
every name/cooldown pair in `AbilityCooldownExport` regardless of whether that ability is tracked
yet, and immediately sets `cooldown_seconds` on any already-tracked ability whose name matches,
since real cooldowns are game data rather than something derivable from our logs. Abilities added
later (single or bulk) auto-fill `cooldown_seconds` from the stored export if left blank, so
officers don't need to add the ability before importing.

Adding/editing/deleting/bulk-adding a `TrackedAbility`, or importing cooldowns, auto-triggers a
reanalyze in the background (`bot/wcl_reanalyze.py:spawn_reanalyze_subprocess`, spawning
`scripts/reanalyze_fights.py` as a separate OS process rather than calling
`reanalyze_all_fights()` in-process, since that loop is pure CPU-bound Python with no `await`
inside it and would otherwise block the web server's event loop for the whole pass) so the change
applies to already-ingested pulls immediately. The tab also has a smaller Required Buff Groups
CRUD section (label + comma-separated spell IDs), same inline-edit card pattern.

Loot tab
--------
CRUD for the Droptimizer presets. A Consumable Options section (kind/label/slug) is added first,
since the preset sections below can only pick from options that already exist; the Add form's
SimC slug field auto-fills lowercase-with-underscores from whatever's typed in Label, stopping the
moment the slug field itself is edited by hand. Below it sit Droptimizer Consumables by Spec,
SimC Talents by Spec (`SimcTalentPreset`) and Crafted Stats by Spec
(`DroptimizerCraftedStatsPreset`, whose dropdown options come from
`bot.raidbots_automation.PREFERRED_STATS_OPTIONS`, validated server-side against that same list on
both add and edit). Crafted Stats by Spec is shared by both automations: Raidbots' own "Preferred
Stats" dropdown and QE Live's "Secondaries" dropdown (see `bot.qe_automation`'s module docstring
for how a PREFERRED_STATS_OPTIONS value maps onto QE Live's differently-shaped option list).

All three preset sections render as a dense grid of small class+spec buttons (just the name, up to
10 per row) rather than full detail cards, since a roster's worth of presets doesn't fit readably
otherwise: clicking one opens a shared modal (one per section, repopulated per-card via `data-*`
attributes, same pattern as the Edit Expansion/Edit Mount modals) showing the flask/food/potion
summary, the full talent string (click-to-copy, toasts via `showToast`), or the preferred-stats
summary, with Edit/Delete inside, colored to match the card's class via `data-color`. Every spec
field (in the Add forms and the edit modals) is a `<select>` populated client-side from
`shared/class_data.py:CLASS_SPECS` (embedded once as JSON, `updateSpecOptions()` in index.html)
filtered to whichever class is currently selected in that same form, rather than free text.

Vault tab
---------
Three side-by-side controls edit the officer-wide reminder settings on the single `AppSetting`
row (see its docstring in shared/models.py for the exact placeholders each message template
accepts). "M+ slots required" (`POST /settings/vault-mplus-slots-required`) auto-saves on change,
fragment-scoped, same pattern as the per-raider toggles below -- a single select isn't worth
gating behind an explicit Save button. The two reminder message templates
(`POST /settings/vault-config/mplus-message` / `.../options-message`) use the same view-mode/
edit-mode `toggleEdit()` pattern as every other inline-editable row on this page (e.g.
`render_buff_group_card` above): plain text plus an Edit button by default, an Edit click reveals
a textarea with Save/Cancel, submitted as a plain full-page `data-fetch` swap so the page
re-renders back into view-mode with the new text. Each message has its own route (rather than one
combined form like the per-raider toggles' two-checkboxes-one-form trick) since they're edited and
submitted independently, not together. Both are validated server-side
(`_validate_message_template`) by rendering them against dummy placeholder values before saving,
so a typo can't reach `bot/cogs/vault_reminders.py`'s send loop.

Below that, lists every active, Discord-linked raider with two toggle switches per row
(`Raider.vault_mplus_done`/`vault_fully_done`) for the same reminder. Both toggles submit together
as one fragment-scoped request (`web/templates/settings/_vault_row.html`,
`POST /settings/roster/{id}/vault-flags`) via the `form=""` attribute rather than two separate
`<form>`s nested in the row: a `<form>` can't legally sit between `<td>`s in a `<tr>` (browsers
foster-parent it out of the table), and an earlier two-form version that mirrored each other's
state via a hidden field was confirmed to race and silently drop an edit when both toggles were
clicked in quick succession. Fragment-scoped rather than a full-page swap for the same reason
/raid/'s Sim Spec selector is: a page refresh mid-save can't cancel the request and lose the
toggle.
"""

import json
from base64 import b64encode
from collections import defaultdict
from datetime import date
from io import BytesIO
from urllib.parse import quote

import httpx
from PIL import Image
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from bot.raidbots_automation import PREFERRED_STATS_OPTIONS
from bot.tracked_abilities import (
    WOW_CLASSES,
    backfill_tracked_abilities,
    browse_class_abilities,
    lookup_exported_cooldown,
    parse_cooldown_export,
    store_cooldown_export,
)
from bot.wcl_analysis import custom_boss_logic
from bot.wcl_enchants import ENCHANT_SLOT_LABELS
from bot.wcl_reanalyze import lookup_ability, spawn_reanalyze_subprocess
from shared.app_settings import get_app_settings
from shared.class_data import CLASS_SPECS
from shared.season_resolution import current_season
from shared.vault import MAX_MPLUS_SLOTS_REQUIRED
from shared.models import (
    AbilityDisplayName,
    Boss,
    BossFlaggedAbility,
    BossMapImage,
    BossPositionWindow,
    DroptimizerConsumableOption,
    DroptimizerConsumablePreset,
    DroptimizerCraftedStatsPreset,
    Expansion,
    Fight,
    FightPositionCapture,
    Mount,
    Raider,
    RequiredBuffGroup,
    RequiredEnchant,
    Season,
    SimcTalentPreset,
    Tier,
    TrackedAbility,
    WarcraftLogsReport,
)
from web.config import settings
from web.deps import get_session, require_officer

router = APIRouter(prefix="/settings", dependencies=[Depends(require_officer)])
templates = Jinja2Templates(directory="web/templates")

# Mirrors base.html's `class_colors` Jinja global: duplicated here (not imported from a
# shared source) because that dict only exists as a Jinja template global, and this is the one
# spot in Python that needs it to render a tracked-ability card fragment outside a full page
# render (see bulk_create_tracked_abilities below).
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

# Player-cast abilities that occasionally land in a boss's damage/debuff ability-name cache
# (e.g. absorb/HoT-adjacent spells WCL attributes oddly) but are never something an officer would
# want to flag as an avoidable boss mechanic. Hidden from the flagged-ability search rather than
# exposed as an officer-managed setting, since this is a fixed, small correction to WCL noise, not
# something expected to grow or need per-guild tuning.
NOISE_ABILITY_NAMES = {"Blessing of Sacrifice", "Chi Wave"}

KIND_LABELS_CD = {
    "defensive": "Defensive",
    "external": "External",
    "raid": "Raid cooldown",
    "healing": "Healing cooldown",
    "dps": "DPS cooldown",
    "battle_res": "Battle rez",
    "interrupt": "Interrupt",
    "dispel": "Dispel",
}


def _err(url: str, msg: str) -> str:
    return f"{url}?msg={quote(msg)}"


# ── Expansions ────────────────────────────────────────────────────────────────


@router.get("/", response_class=HTMLResponse)
async def setup_index(
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    expansions = list(
        await session.scalars(
            select(Expansion)
            .options(selectinload(Expansion.tiers).selectinload(Tier.bosses))
            .order_by(Expansion.name)
        )
    )
    seasons_by_expansion: dict[int, list[Season]] = defaultdict(list)
    for season in await session.scalars(select(Season).order_by(Season.name)):
        seasons_by_expansion[season.expansion_id].append(season)
    mounts = list(
        await session.scalars(select(Mount).order_by(Mount.order, Mount.name))
    )
    next_mount_order = max((m.order for m in mounts), default=-1) + 1
    tracked_abilities = list(
        await session.scalars(
            select(TrackedAbility).order_by(
                TrackedAbility.wow_class, TrackedAbility.name
            )
        )
    )
    consumables = [a for a in tracked_abilities if a.wow_class is None]
    class_cooldowns = [a for a in tracked_abilities if a.wow_class is not None]
    buff_groups = list(
        await session.scalars(
            select(RequiredBuffGroup)
            .options(
                selectinload(RequiredBuffGroup.boss)
                .selectinload(Boss.tier)
                .selectinload(Tier.season),
                selectinload(RequiredBuffGroup.tier).selectinload(Tier.season),
            )
            .order_by(RequiredBuffGroup.label)
        )
    )
    # Split into "every boss" groups (boss_id/tier_id both null) and raid-scoped groups bucketed
    # by raid, so the settings page doesn't dump every kind into one flat, unordered grid once
    # there are enough scoped groups to make that hard to scan. A raid-scoped group is either
    # boss_id set (one boss, e.g. a Vantus Rune) or tier_id set (every boss in that raid, e.g. a
    # raid-wide buff only one raid in a multi-raid tier grants). Sorted newest season first (most
    # relevant to an officer right now), then the raid's own display order (Tier.order) and boss
    # order ascending within it -- a tier-scoped group has no boss order of its own, so it sorts
    # ahead of that raid's boss-scoped ones (-1). Tier.order alone is only unique *within* a
    # season (drag-reorder resets per season), so sorting by it alone would interleave unrelated
    # raids from different seasons that happen to share the same order value. Negating the date's
    # ordinal (rather than a bare `reverse=True` sort) flips only the season ordering while
    # leaving tier/boss order ascending within a season. Bucketed into a dict keyed by tier name
    # -- dict insertion order matches the sort since a tier's groups are contiguous after sorting.
    buff_groups_every_boss = [
        g for g in buff_groups if g.boss_id is None and g.tier_id is None
    ]

    def _raid_tier(g: RequiredBuffGroup) -> Tier:
        return g.boss.tier if g.boss_id is not None else g.tier

    raid_scoped_buff_groups = sorted(
        (g for g in buff_groups if g.boss_id is not None or g.tier_id is not None),
        key=lambda g: (
            -_raid_tier(g).season.preseason_start_date.toordinal(),
            _raid_tier(g).order,
            g.boss.order if g.boss_id is not None else -1,
            g.label,
        ),
    )
    buff_groups_by_tier: dict[str, list[RequiredBuffGroup]] = {}
    for g in raid_scoped_buff_groups:
        buff_groups_by_tier.setdefault(_raid_tier(g).name, []).append(g)
    # For the Buff Group form's scope dropdown: RequiredBuffGroup.boss_id/tier_id are both
    # nullable and mutually exclusive (both null = applies to every boss, e.g. a flask/food
    # group; boss_id set = scoped to one boss, e.g. a Vantus Rune, whose spell id differs per
    # boss; tier_id set = scoped to every boss in that raid).
    # Tier.order is only unique *within* a season (drag-reorder resets per season, see Tier's
    # docstring), so ordering by it alone interleaves unrelated raids from different seasons that
    # happen to share the same order value. Join Season too and sort by its start date descending
    # (newest/current season's raids first, most relevant to an officer picking a boss right now)
    # then Tier.order/Boss.order ascending within a season for real raid-progression order.
    all_bosses = list(
        await session.scalars(
            select(Boss)
            .join(Tier)
            .join(Season)
            .options(selectinload(Boss.tier))
            .order_by(Season.preseason_start_date.desc(), Tier.order, Boss.order)
        )
    )
    all_tiers = list(
        await session.scalars(
            select(Tier)
            .join(Season)
            .order_by(Season.preseason_start_date.desc(), Tier.order)
        )
    )
    required_enchants = list(
        await session.scalars(select(RequiredEnchant).order_by(RequiredEnchant.slot))
    )
    droptimizer_consumable_options = list(
        await session.scalars(
            select(DroptimizerConsumableOption).order_by(
                DroptimizerConsumableOption.kind, DroptimizerConsumableOption.label
            )
        )
    )
    droptimizer_consumable_presets = list(
        await session.scalars(
            select(DroptimizerConsumablePreset)
            .options(
                selectinload(DroptimizerConsumablePreset.flask),
                selectinload(DroptimizerConsumablePreset.food),
                selectinload(DroptimizerConsumablePreset.potion),
            )
            .order_by(
                DroptimizerConsumablePreset.wow_class,
                DroptimizerConsumablePreset.spec,
            )
        )
    )
    simc_talent_presets = list(
        await session.scalars(
            select(SimcTalentPreset).order_by(
                SimcTalentPreset.wow_class, SimcTalentPreset.spec
            )
        )
    )
    droptimizer_crafted_stats_presets = list(
        await session.scalars(
            select(DroptimizerCraftedStatsPreset).order_by(
                DroptimizerCraftedStatsPreset.wow_class,
                DroptimizerCraftedStatsPreset.spec,
            )
        )
    )
    # Same active/Discord-linked population the Tuesday vault reminder cog itself considers
    # (bot/cogs/vault_reminders.py), so a raider not shown here would never be reminded anyway.
    vault_raiders = list(
        await session.scalars(
            select(Raider)
            .where(
                Raider.is_active == True,  # noqa: E712
                Raider.discord_id.is_not(None),
            )
            .order_by(Raider.character_name)
        )
    )
    live_season = await current_season(session)
    app_settings = await get_app_settings(session)
    return templates.TemplateResponse(
        "settings/index.html",
        {
            "request": request,
            "user": user,
            "vault_settings": app_settings,
            "max_mplus_slots_required": MAX_MPLUS_SLOTS_REQUIRED,
            "expansions": expansions,
            "seasons_by_expansion": seasons_by_expansion,
            "live_season_id": live_season.id if live_season else None,
            "mounts": mounts,
            "next_mount_order": next_mount_order,
            "consumables": consumables,
            "class_cooldowns": class_cooldowns,
            "wow_classes": WOW_CLASSES,
            "class_specs": CLASS_SPECS,
            "buff_groups": buff_groups,
            "buff_groups_every_boss": buff_groups_every_boss,
            "buff_groups_by_tier": buff_groups_by_tier,
            "required_enchants": required_enchants,
            "enchant_slot_labels": ENCHANT_SLOT_LABELS,
            "all_bosses": all_bosses,
            "all_tiers": all_tiers,
            "droptimizer_consumable_options": droptimizer_consumable_options,
            "droptimizer_consumable_presets": droptimizer_consumable_presets,
            "simc_talent_presets": simc_talent_presets,
            "droptimizer_crafted_stats_presets": droptimizer_crafted_stats_presets,
            "preferred_stats_options": PREFERRED_STATS_OPTIONS,
            "vault_raiders": vault_raiders,
        },
    )


@router.post("/expansions")
async def create_expansion(
    name: str = Form(...),
    slug: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    session.add(Expansion(name=name, slug=slug))
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        return RedirectResponse(
            url=_err("/settings/", f"An expansion with slug '{slug}' already exists"),
            status_code=303,
        )
    return RedirectResponse(url="/settings/", status_code=303)


@router.post("/expansions/{expansion_id}/edit")
async def update_expansion(
    expansion_id: int,
    name: str = Form(...),
    slug: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    expansion = await session.get(Expansion, expansion_id)
    if expansion:
        expansion.name = name
        expansion.slug = slug
        await session.commit()
    return RedirectResponse(url="/settings/", status_code=303)


@router.post("/expansions/{expansion_id}/delete")
async def delete_expansion(
    expansion_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    expansion = await session.get(Expansion, expansion_id)
    if expansion:
        try:
            await session.delete(expansion)
            await session.commit()
        except IntegrityError:
            await session.rollback()
            return RedirectResponse(
                url=_err("/settings/", "Cannot delete: expansion has tiers"),
                status_code=303,
            )
    return RedirectResponse(url="/settings/", status_code=303)


# ── Seasons (see shared/models.py:Season for what the two dates drive) ─────────


@router.post("/seasons")
async def create_season(
    expansion_id: int = Form(...),
    name: str = Form(...),
    slug: str = Form(...),
    preseason_start_date: date = Form(...),
    season_start_date: date = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    session.add(
        Season(
            expansion_id=expansion_id,
            name=name,
            slug=slug,
            preseason_start_date=preseason_start_date,
            season_start_date=season_start_date,
        )
    )
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        return RedirectResponse(
            url=_err("/settings/", f"{name} already exists for that expansion"),
            status_code=303,
        )

    # end_date is otherwise unused (Season.current_season() never consults it) and always
    # meant to equal whichever season supersedes it, so close out the season this one replaces
    # automatically rather than relying on an officer to remember to set it by hand.
    previous_open = await session.scalar(
        select(Season)
        .where(
            Season.expansion_id == expansion_id,
            Season.end_date.is_(None),
            Season.name != name,
        )
        .order_by(Season.id.desc())
        .limit(1)
    )
    if previous_open:
        previous_open.end_date = preseason_start_date
        await session.commit()

    return RedirectResponse(url="/settings/", status_code=303)


@router.post("/seasons/{season_id}/edit")
async def update_season(
    season_id: int,
    expansion_id: int = Form(...),
    name: str = Form(...),
    slug: str = Form(...),
    preseason_start_date: date = Form(...),
    season_start_date: date = Form(...),
    end_date: str | None = Form(None),
    crests_uncapped_date: str | None = Form(None),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    season = await session.get(Season, season_id)
    if season:
        season.crests_uncapped_date = (
            date.fromisoformat(crests_uncapped_date) if crests_uncapped_date else None
        )
        season.expansion_id = expansion_id
        season.name = name
        season.slug = slug
        season.preseason_start_date = preseason_start_date
        season.season_start_date = season_start_date
        season.end_date = date.fromisoformat(end_date) if end_date else None
        await session.commit()
    return RedirectResponse(url="/settings/", status_code=303)


@router.post("/seasons/{season_id}/delete")
async def delete_season(
    season_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    season = await session.get(Season, season_id)
    if season:
        try:
            await session.delete(season)
            await session.commit()
        except IntegrityError:
            await session.rollback()
            return RedirectResponse(
                url=_err("/settings/", "Cannot delete: season has raids"),
                status_code=303,
            )
        return RedirectResponse(url="/settings/", status_code=303)
    return RedirectResponse(url="/settings/", status_code=303)


# ── Tiers ─────────────────────────────────────────────────────────────────────


@router.post("/tiers")
async def create_tier(
    expansion_id: int = Form(...),
    name: str = Form(...),
    slug: str = Form(...),
    season_id: int = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    max_order = await session.scalar(
        select(func.max(Tier.order)).where(Tier.expansion_id == expansion_id)
    )
    session.add(
        Tier(
            expansion_id=expansion_id,
            name=name,
            slug=slug,
            season_id=season_id,
            order=(max_order or 0) + 1,
        )
    )
    await session.commit()
    return RedirectResponse(url="/settings/", status_code=303)


@router.post("/tiers/{tier_id}/edit")
async def update_tier(
    tier_id: int,
    name: str = Form(...),
    slug: str = Form(...),
    season_id: int = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    tier = await session.get(Tier, tier_id)
    if tier:
        tier.name = name
        tier.slug = slug
        tier.season_id = season_id
        await session.commit()
    return RedirectResponse(url="/settings/", status_code=303)


@router.post("/tiers/{tier_id}/delete")
async def delete_tier(
    tier_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    tier = await session.get(Tier, tier_id)
    if tier:
        try:
            await session.delete(tier)
            await session.commit()
        except IntegrityError:
            await session.rollback()
            return RedirectResponse(
                url=_err("/settings/", "Cannot delete: tier has bosses"),
                status_code=303,
            )
        return RedirectResponse(url="/settings/", status_code=303)
    return RedirectResponse(url="/settings/", status_code=303)


@router.post("/tiers/reorder")
async def reorder_tiers(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    data = await request.json()
    for index, tier_id in enumerate(data.get("tier_ids", [])):
        tier = await session.get(Tier, int(tier_id))
        if tier:
            tier.order = index
    await session.commit()
    return JSONResponse({"ok": True})


# ── Bosses ────────────────────────────────────────────────────────────────────


@router.post("/bosses")
async def create_boss(
    tier_id: int = Form(...),
    name: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    max_order = await session.scalar(
        select(func.max(Boss.order)).where(Boss.tier_id == tier_id)
    )
    session.add(Boss(tier_id=tier_id, name=name, order=(max_order or 0) + 1))
    await session.commit()
    return RedirectResponse(url="/settings/", status_code=303)


@router.get("/bosses/{boss_id}/edit", response_class=HTMLResponse)
async def edit_boss_form(
    request: Request,
    boss_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    boss = await session.scalar(
        select(Boss)
        .where(Boss.id == boss_id)
        .options(
            selectinload(Boss.flagged_abilities),
            selectinload(Boss.ability_display_names),
            selectinload(Boss.position_windows),
            selectinload(Boss.map_images),
            selectinload(Boss.tier).selectinload(Tier.expansion),
        )
    )
    return templates.TemplateResponse(
        "settings/boss_form.html",
        {
            "request": request,
            "user": user,
            "boss": boss,
            "custom_logic": custom_boss_logic(boss.name) if boss else [],
            "ability_display_names_by_id": (
                {e.ability_id: e.display_name for e in boss.ability_display_names}
                if boss
                else {}
            ),
        },
    )


@router.post("/bosses/{boss_id}/edit")
async def update_boss(
    boss_id: int,
    name: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    boss = await session.get(Boss, boss_id)
    if boss:
        boss.name = name
        await session.commit()
    return RedirectResponse(url="/settings/", status_code=303)


@router.post("/bosses/reorder")
async def reorder_bosses(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    data = await request.json()
    for index, boss_id in enumerate(data.get("boss_ids", [])):
        boss = await session.get(Boss, int(boss_id))
        if boss:
            boss.order = index + 1
    await session.commit()
    return JSONResponse({"ok": True})


@router.post("/bosses/{boss_id}/delete")
async def delete_boss(
    boss_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    boss = await session.get(Boss, boss_id)
    if boss:
        try:
            await session.delete(boss)
            await session.commit()
        except IntegrityError:
            await session.rollback()
            return RedirectResponse(
                url=_err("/settings/", "Cannot delete: boss has kill records"),
                status_code=303,
            )
        return RedirectResponse(url="/settings/", status_code=303)
    return RedirectResponse(url="/settings/", status_code=303)


# ── Boss Flagged Abilities (avoidable damage + heal-absorb debuffs) ──────────


async def _search_boss_ability_names(
    session: AsyncSession,
    boss_name: str,
    column: str,
    q: str,
    exclude_ids: set[int] = frozenset(),
    include_death_only: bool = False,
    include_debuffs: bool = False,
    include_boss_casts: bool = False,
) -> list[dict]:
    """Search names in this boss's own ingested `column` cache (dozens of entries), rather
    than requiring officers to type/guess the exact WCL spelling or unnesting the raw event
    list directly (tens of thousands of events per pull: confirmed 13s+ per keystroke on a
    boss with 234 ingested pulls). An empty `q` browses everything. `column` is always one of
    the two literals passed by the routes below, never user input, so it's safe to interpolate.
    `exclude_ids` drops ability ids already added for this boss (in whichever table the caller's
    context cares about) from the results, since matching keys off `ability_id` not `name` (see
    BossFlaggedAbility): filtered in Python rather than SQL since the result set is already
    capped at 50 rows. Deduped by `(name, ability_id)`, not name alone: two different spell ids
    can share the same display name (e.g. The Twin Fangs' three "Stone Breaker" ids), and each
    must surface as its own selectable result rather than collapsing into one. Results are also
    filtered against NOISE_ABILITY_NAMES, a small fixed list of player-cast spells that
    occasionally end up in these caches but are never boss mechanics worth flagging.

    `include_death_only=True` (used by the avoidable-damage/display-name search, not
    heal-absorb) additionally unions in FightRawEvents.death_only_ability_names: killing
    abilities that never generated a DamageTaken event at all (see
    bot/wcl_analysis.py:distinct_death_only_ability_names), so an outright-kill mechanic with no
    damage log entry is still findable here instead of requiring the officer to already know its
    spell id.

    `include_debuffs=True` (used by both the avoidable-damage and display-name searches, which
    share this endpoint -- not heal-absorb, which already searches `debuff_ability_names`
    directly) also unions in `debuff_ability_names`, so a mechanic that only ever logs as a
    debuff apply (never its own DamageTaken event) is still visible here instead of silently
    missing from the officer's search -- the risk that motivated this: officers browsing for
    avoidable damage have no way to know an id they can't see even exists, and a debuff-only
    ability (e.g. one only ever flaggable as heal_absorb) still needs to be nameable via Ability
    Display Names. `avoidable_damage_hits()` only scans DamageTaken events though, so a
    debuff-only result can never actually be detected as an avoidable-damage hit; these are
    tagged `source="debuff"` so the avoidable-abilities UI can show them for visibility (Wowhead
    link included) while blocking them from being picked as avoidable damage (see
    flagged_section's JS) -- the display-name search has no such restriction, since naming a
    debuff doesn't depend on DamageTaken matching.

    `include_boss_casts=True` (used only by the display-name search, not avoidable-damage/
    heal-absorb: a plain cast has nothing for either of those to match against) also unions in
    FightRawEvents.boss_cast_ability_names, so any boss/add ability ever cast (the "boss timers"
    dataset -- see bot/wcl_analysis.py:boss_cast_usage_entries) is nameable here too, not just
    damage/debuff-causing mechanics.

    Each result's `source` is one of "damage"/"death_only"/"debuff"/"boss_cast". If the same
    (name, ability_id) shows up from more than one source -- e.g. a real damage hit in one pull,
    a death-only kill in another -- "damage" wins, then "death_only", then "debuff", then
    "boss_cast", since a cast-only tag should only surface when there's truly no other way to
    detect that id.
    """
    base_source = "damage" if column == "damage_ability_names" else "debuff"
    query = f"""
        SELECT elem->>'name' AS name, elem->>'ability_id' AS ability_id,
               elem->>'icon' AS icon, '{base_source}' AS source
        FROM fight_raw_events fre
        JOIN fights f ON f.id = fre.fight_id
        CROSS JOIN LATERAL jsonb_array_elements(fre.{column}::jsonb) AS elem
        WHERE lower(f.boss_name) = lower(:boss_name) AND elem->>'name' ILIKE :q
    """
    if include_death_only:
        query += """
            UNION ALL
            SELECT elem->>'name' AS name, elem->>'ability_id' AS ability_id,
                   elem->>'icon' AS icon, 'death_only' AS source
            FROM fight_raw_events fre
            JOIN fights f ON f.id = fre.fight_id
            CROSS JOIN LATERAL jsonb_array_elements(fre.death_only_ability_names::jsonb) AS elem
            WHERE lower(f.boss_name) = lower(:boss_name) AND elem->>'name' ILIKE :q
        """
    if include_debuffs:
        query += """
            UNION ALL
            SELECT elem->>'name' AS name, elem->>'ability_id' AS ability_id,
                   elem->>'icon' AS icon, 'debuff' AS source
            FROM fight_raw_events fre
            JOIN fights f ON f.id = fre.fight_id
            CROSS JOIN LATERAL jsonb_array_elements(fre.debuff_ability_names::jsonb) AS elem
            WHERE lower(f.boss_name) = lower(:boss_name) AND elem->>'name' ILIKE :q
        """
    if include_boss_casts:
        query += """
            UNION ALL
            SELECT elem->>'name' AS name, elem->>'ability_id' AS ability_id,
                   elem->>'icon' AS icon, 'boss_cast' AS source
            FROM fight_raw_events fre
            JOIN fights f ON f.id = fre.fight_id
            CROSS JOIN LATERAL jsonb_array_elements(fre.boss_cast_ability_names::jsonb) AS elem
            WHERE lower(f.boss_name) = lower(:boss_name) AND elem->>'name' ILIKE :q
        """
    result = await session.execute(text(query), {"boss_name": boss_name, "q": f"%{q}%"})
    source_priority = {"damage": 0, "death_only": 1, "debuff": 2, "boss_cast": 3}
    merged: dict[tuple[str, str], dict] = {}
    for row in result:
        if row.ability_id is None or int(row.ability_id) in exclude_ids:
            continue
        if row.name in NOISE_ABILITY_NAMES:
            continue
        key = (row.name, row.ability_id)
        existing = merged.get(key)
        if (
            existing is None
            or source_priority[row.source] < source_priority[existing["source"]]
        ):
            merged[key] = {
                "name": row.name,
                "ability_id": row.ability_id,
                "icon": row.icon,
                "source": row.source,
            }
    return sorted(merged.values(), key=lambda a: (a["name"], int(a["ability_id"])))[:50]


async def _apply_display_names(
    session: AsyncSession, boss_id: int, results: list[dict]
) -> list[dict]:
    """Overlay this boss's officer-given `AbilityDisplayName`s onto search results' `name`,
    keyed by ability_id, so a renamed ability (e.g. "Fixate" -> "Void Swarm") reads the same way
    in the Avoidable Abilities/Heal Absorb Debuffs search as it does everywhere else it's since
    been renamed. The raw WCL name is kept as `raw_name` rather than discarded, since the
    Ability Display Names section's own search deliberately keeps showing the original name (an
    officer renaming an ability needs to see what it's actually called in WCL).
    """
    if not results:
        return results
    display_names = dict(
        (
            await session.execute(
                select(
                    AbilityDisplayName.ability_id, AbilityDisplayName.display_name
                ).where(AbilityDisplayName.boss_id == boss_id)
            )
        ).all()
    )
    if not display_names:
        return results
    for r in results:
        renamed = display_names.get(int(r["ability_id"]))
        if renamed:
            r["raw_name"] = r["name"]
            r["name"] = renamed
    return results


async def _lookup_boss_ability(
    session: AsyncSession, boss_name: str, column: str, name: str
) -> tuple[int | None, str | None]:
    """Ability id/icon for `name` from this boss's own ingested `column` cache, mirroring
    bot/wcl_reanalyze.py:lookup_ability but scoped to this boss rather than global.
    """
    row = (
        await session.execute(
            text(
                f"""
                SELECT (elem->>'ability_id')::int AS ability_id, elem->>'icon' AS icon
                FROM fight_raw_events fre
                JOIN fights f ON f.id = fre.fight_id
                CROSS JOIN LATERAL jsonb_array_elements(fre.{column}::jsonb) AS elem
                WHERE lower(f.boss_name) = lower(:boss_name) AND elem->>'name' = :name
                LIMIT 1
                """
            ),
            {"boss_name": boss_name, "name": name},
        )
    ).first()
    return (row.ability_id, row.icon) if row else (None, None)


async def _lookup_boss_ability_icon_by_id(
    session: AsyncSession,
    boss_name: str,
    column: str,
    ability_id: int,
    also_check_death_only: bool = False,
) -> str | None:
    """Icon for a known ability_id from this boss's own ingested `column` cache: used when the
    id is already known (a search-result click, see flagged_section's JS) rather than resolved
    by name, since two different spells can share a display name (see BossFlaggedAbility).

    `also_check_death_only=True` falls back to FightRawEvents.death_only_ability_names when not
    found in `column`, for an ability that only ever showed up as a killing blow with no
    DamageTaken event (see _search_boss_ability_names's own death_only union).
    """
    row = (
        await session.execute(
            text(
                f"""
                SELECT elem->>'icon' AS icon
                FROM fight_raw_events fre
                JOIN fights f ON f.id = fre.fight_id
                CROSS JOIN LATERAL jsonb_array_elements(fre.{column}::jsonb) AS elem
                WHERE lower(f.boss_name) = lower(:boss_name)
                  AND (elem->>'ability_id')::int = :ability_id
                LIMIT 1
                """
            ),
            {"boss_name": boss_name, "ability_id": ability_id},
        )
    ).first()
    if row is not None:
        return row.icon
    if not also_check_death_only:
        return None
    row = (
        await session.execute(
            text(
                """
                SELECT elem->>'icon' AS icon
                FROM fight_raw_events fre
                JOIN fights f ON f.id = fre.fight_id
                CROSS JOIN LATERAL jsonb_array_elements(fre.death_only_ability_names::jsonb) AS elem
                WHERE lower(f.boss_name) = lower(:boss_name)
                  AND (elem->>'ability_id')::int = :ability_id
                LIMIT 1
                """
            ),
            {"boss_name": boss_name, "ability_id": ability_id},
        )
    ).first()
    return row.icon if row else None


async def _create_flagged_ability(
    session: AsyncSession,
    boss_id: int,
    name: str,
    kind: str,
    column: str,
    ability_id: int | None,
) -> RedirectResponse:
    boss = await session.get(Boss, boss_id)
    if boss is None:
        return RedirectResponse(url="/settings/", status_code=303)
    # ability_id is set when the officer picked a search result (see flagged_section's JS) --
    # trust it directly rather than re-resolving by name, since two different spells can share a
    # display name (e.g. Midnight Falls' two "Dark Constellation" ids) and a name-based lookup
    # can't tell which one was actually clicked. Only falls back to the ambiguous by-name lookup
    # when the officer typed a name manually instead of searching.
    icon = None
    if ability_id is not None:
        icon = await _lookup_boss_ability_icon_by_id(
            session,
            boss.name,
            column,
            ability_id,
            also_check_death_only=(column == "damage_ability_names"),
        )
    else:
        ability_id, icon = await _lookup_boss_ability(session, boss.name, column, name)
    if ability_id is None:
        return RedirectResponse(
            url=_err(
                f"/settings/bosses/{boss_id}/edit",
                f'"{name}" not found in this boss\'s ingested logs: search and select it '
                "rather than typing the name (matching now keys off the spell id, since WCL "
                "sometimes gives two different spells the same display name)",
            ),
            status_code=303,
        )
    session.add(
        BossFlaggedAbility(
            boss_id=boss_id, name=name, kind=kind, ability_id=ability_id, icon=icon
        )
    )
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        return RedirectResponse(
            url=_err(
                f"/settings/bosses/{boss_id}/edit",
                f"{name} is already flagged for this boss",
            ),
            status_code=303,
        )
    return RedirectResponse(url=f"/settings/bosses/{boss_id}/edit", status_code=303)


@router.get("/bosses/{boss_id}/avoidable-abilities/search")
async def search_avoidable_abilities(
    boss_id: int,
    q: str = Query(""),
    for_display_names: bool = Query(
        False,
        description=(
            "The display-name section reuses this endpoint (see AbilityDisplayName) but should "
            "exclude ids already in ability_display_names rather than ids already flagged as "
            "avoidable damage."
        ),
    ),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> JSONResponse:
    boss = await session.get(Boss, boss_id)
    if boss is None:
        return JSONResponse([])
    if for_display_names:
        exclude_ids = set(
            (
                await session.execute(
                    select(AbilityDisplayName.ability_id).where(
                        AbilityDisplayName.boss_id == boss_id
                    )
                )
            )
            .scalars()
            .all()
        )
    else:
        exclude_ids = set(
            (
                await session.execute(
                    select(BossFlaggedAbility.ability_id).where(
                        BossFlaggedAbility.boss_id == boss_id,
                        BossFlaggedAbility.kind == "avoidable_damage",
                    )
                )
            )
            .scalars()
            .all()
        )
    results = await _search_boss_ability_names(
        session,
        boss.name,
        "damage_ability_names",
        q,
        exclude_ids,
        include_death_only=True,
        include_debuffs=True,
        include_boss_casts=for_display_names,
    )
    if not for_display_names:
        results = await _apply_display_names(session, boss_id, results)
    return JSONResponse(results)


@router.post(
    "/bosses/{boss_id}/avoidable-abilities",
    dependencies=[Depends(require_officer)],
)
async def create_avoidable_ability(
    boss_id: int,
    name: str = Form(...),
    ability_id: int | None = Form(None),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    return await _create_flagged_ability(
        session, boss_id, name, "avoidable_damage", "damage_ability_names", ability_id
    )


@router.get("/bosses/{boss_id}/heal-absorb-debuffs/search")
async def search_heal_absorb_debuffs(
    boss_id: int,
    q: str = Query(""),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> JSONResponse:
    boss = await session.get(Boss, boss_id)
    if boss is None:
        return JSONResponse([])
    exclude_ids = set(
        (
            await session.execute(
                select(BossFlaggedAbility.ability_id).where(
                    BossFlaggedAbility.boss_id == boss_id,
                    BossFlaggedAbility.kind == "heal_absorb",
                )
            )
        )
        .scalars()
        .all()
    )
    results = await _search_boss_ability_names(
        session, boss.name, "debuff_ability_names", q, exclude_ids
    )
    results = await _apply_display_names(session, boss_id, results)
    return JSONResponse(results)


@router.post(
    "/bosses/{boss_id}/heal-absorb-debuffs",
    dependencies=[Depends(require_officer)],
)
async def create_heal_absorb_debuff(
    boss_id: int,
    name: str = Form(...),
    ability_id: int | None = Form(None),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    return await _create_flagged_ability(
        session, boss_id, name, "heal_absorb", "debuff_ability_names", ability_id
    )


@router.post(
    "/flagged-abilities/{flagged_ability_id}/delete",
    dependencies=[Depends(require_officer)],
)
async def delete_flagged_ability(
    flagged_ability_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    ability = await session.get(BossFlaggedAbility, flagged_ability_id)
    if ability:
        boss_id = ability.boss_id
        await session.delete(ability)
        await session.commit()
        return RedirectResponse(url=f"/settings/bosses/{boss_id}/edit", status_code=303)
    return RedirectResponse(url="/settings/", status_code=303)


# ── Boss Position Windows (for the /logs/ position-playback view) ────────────


@router.post(
    "/bosses/{boss_id}/position-windows",
    dependencies=[Depends(require_officer)],
)
async def create_position_window(
    boss_id: int,
    label: str = Form(...),
    start_phase_id: int = Form(...),
    start_offset_seconds: int = Form(0),
    end_phase_id: int = Form(...),
    end_offset_seconds: int = Form(0),
    map_image_id: int | None = Form(None),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    boss = await session.get(Boss, boss_id)
    if boss is None:
        return RedirectResponse(url="/settings/", status_code=303)
    max_order = await session.scalar(
        select(func.max(BossPositionWindow.sort_order)).where(
            BossPositionWindow.boss_id == boss_id
        )
    )
    session.add(
        BossPositionWindow(
            boss_id=boss_id,
            label=label,
            sort_order=(max_order + 1) if max_order is not None else 0,
            start_phase_id=start_phase_id,
            start_offset_ms=start_offset_seconds * 1000,
            end_phase_id=end_phase_id,
            end_offset_ms=end_offset_seconds * 1000,
            map_image_id=map_image_id,
        )
    )
    await session.commit()
    return RedirectResponse(url=f"/settings/bosses/{boss_id}/edit", status_code=303)


@router.post("/position-windows/reorder", dependencies=[Depends(require_officer)])
async def reorder_position_windows(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    """Persists a boss's drag-to-reorder of its position windows. Body: {"window_ids": [...]} in
    the new top-to-bottom order; sort_order is rewritten to match (see BossPositionWindow and
    Boss.position_windows). Same shape as reorder_tiers/reorder_bosses.
    """
    data = await request.json()
    for index, window_id in enumerate(data.get("window_ids", [])):
        window = await session.get(BossPositionWindow, int(window_id))
        if window:
            window.sort_order = index
    await session.commit()
    return JSONResponse({"ok": True})


@router.post(
    "/position-windows/{window_id}/duplicate",
    dependencies=[Depends(require_officer)],
)
async def duplicate_position_window(
    window_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    """Copies an existing window's map image, calibrated zoom/offset, and bounding_box into a new
    window, for bosses with several windows sharing the same background image and framing (e.g.
    "Line + Spread 1/2/3"): saves re-doing both the drag/zoom calibration and the box entry in
    /logs/ from scratch each time. Phase config is copied too as a starting point, since
    same-mechanic windows are often close; officers rename/adjust all of it via the normal edit
    form afterward, including Recalibrate if the copied box turns out wrong for the new window.
    """
    window = await session.get(BossPositionWindow, window_id)
    if window is None:
        return RedirectResponse(url="/settings/", status_code=303)
    max_order = await session.scalar(
        select(func.max(BossPositionWindow.sort_order)).where(
            BossPositionWindow.boss_id == window.boss_id
        )
    )
    session.add(
        BossPositionWindow(
            boss_id=window.boss_id,
            label=f"{window.label} copy",
            sort_order=(max_order + 1) if max_order is not None else 0,
            start_phase_id=window.start_phase_id,
            start_offset_ms=window.start_offset_ms,
            end_phase_id=window.end_phase_id,
            end_offset_ms=window.end_offset_ms,
            map_image_id=window.map_image_id,
            zoom=window.zoom,
            offset_x_pct=window.offset_x_pct,
            offset_y_pct=window.offset_y_pct,
            bounding_box=window.bounding_box,
        )
    )
    await session.commit()
    return RedirectResponse(
        url=f"/settings/bosses/{window.boss_id}/edit", status_code=303
    )


@router.post(
    "/position-windows/{window_id}/edit",
    dependencies=[Depends(require_officer)],
)
async def edit_position_window(
    window_id: int,
    label: str = Form(...),
    start_phase_id: int = Form(...),
    start_offset_seconds: int = Form(0),
    end_phase_id: int = Form(...),
    end_offset_seconds: int = Form(0),
    map_image_id: int | None = Form(None),
    zoom: float | None = Form(None),
    offset_x_pct: float | None = Form(None),
    offset_y_pct: float | None = Form(None),
    bbox_min_x: str | None = Form(None),
    bbox_min_y: str | None = Form(None),
    bbox_max_x: str | None = Form(None),
    bbox_max_y: str | None = Form(None),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    """Saves everything the Position Window modal edits in one submission: basic config (label/
    phases/offsets/map image) plus, whichever of the calibration panel's fields actually rendered
    (see _position_calibration.html: zoom/offset need only a map image; bounding_box can be
    typed in manually even with no captured pull yet, e.g. copied from another environment's
    calibration, but the four inputs stay nameless in the DOM until the officer edits one, so an
    untouched box section doesn't overwrite an uncalibrated window with zeros: hence these
    arrive as strings that may be "" rather than floats, since FastAPI/pydantic rejects "" for a
    float field outright), its zoom/offset (image crop, see BossPositionWindow.crop_box) and
    bounding_box (dot coordinate frame, see bot/wcl_positions.py:derive_bounding_box). One button,
    one request, rather than three separate forms/endpoints.
    """
    window = await session.get(BossPositionWindow, window_id)
    if window is None:
        return RedirectResponse(url="/settings/", status_code=303)
    window.label = label
    window.start_phase_id = start_phase_id
    window.start_offset_ms = start_offset_seconds * 1000
    window.end_phase_id = end_phase_id
    window.end_offset_ms = end_offset_seconds * 1000
    image_changed = map_image_id != window.map_image_id
    window.map_image_id = map_image_id
    if zoom is not None and offset_x_pct is not None and offset_y_pct is not None:
        window.zoom = max(zoom, 1.0)
        window.offset_x_pct = min(max(offset_x_pct, 0), 100)
        window.offset_y_pct = min(max(offset_y_pct, 0), 100)
    elif image_changed:
        # A different (or removed) image has different dimensions/framing than whatever the old
        # zoom/offset was tuned for: reset to the full image rather than silently applying a
        # stale view.
        window.zoom = 1.0
        window.offset_x_pct = 50
        window.offset_y_pct = 50
    bbox_values = [bbox_min_x, bbox_min_y, bbox_max_x, bbox_max_y]
    if all(v not in (None, "") for v in bbox_values):
        min_x, min_y, max_x, max_y = (float(v) for v in bbox_values)
        window.bounding_box = {
            "minX": min_x,
            "minY": min_y,
            "maxX": max_x,
            "maxY": max_y,
        }
    # Cached captures were fetched/normalized using the old phase/offset/bounding_box config --
    # delete them so the next view re-fetches from WCL and re-normalizes using the edited config
    # instead of serving stale samples.
    await session.execute(
        delete(FightPositionCapture).where(FightPositionCapture.window_id == window_id)
    )
    await session.commit()
    return RedirectResponse(
        url=f"/settings/bosses/{window.boss_id}/edit", status_code=303
    )


@router.post(
    "/bosses/{boss_id}/map-images",
    dependencies=[Depends(require_officer)],
)
async def upload_boss_map_image(
    boss_id: int,
    image: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    """Stores an officer-supplied background image (e.g. a zone map exported from the game
    client) available to any of this boss's position windows. A plain (non-ajax) form
    submission, same as import_cooldowns, since file uploads can't go through the data-fetch
    pattern's URLSearchParams(FormData) body.
    """
    boss = await session.get(Boss, boss_id)
    if boss is None:
        return RedirectResponse(url="/settings/", status_code=303)
    contents = await image.read()
    with Image.open(BytesIO(contents)) as pil_image:
        width, height = pil_image.size
    session.add(
        BossMapImage(
            boss_id=boss_id,
            image=contents,
            content_type=image.content_type,
            width=width,
            height=height,
            filename=image.filename or "uploaded image",
        )
    )
    await session.commit()
    return RedirectResponse(url=f"/settings/bosses/{boss_id}/edit", status_code=303)


@router.post(
    "/map-images/{image_id}/delete",
    dependencies=[Depends(require_officer)],
)
async def delete_boss_map_image(
    image_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    image = await session.get(BossMapImage, image_id)
    if image is None:
        return RedirectResponse(url="/settings/", status_code=303)
    in_use = await session.scalar(
        select(BossPositionWindow.id).where(BossPositionWindow.map_image_id == image_id)
    )
    if in_use is not None:
        return RedirectResponse(
            url=_err(
                f"/settings/bosses/{image.boss_id}/edit",
                "Can't delete an image still selected by a position window: "
                "change those windows to another image (or None) first.",
            ),
            status_code=303,
        )
    boss_id = image.boss_id
    await session.delete(image)
    await session.commit()
    return RedirectResponse(url=f"/settings/bosses/{boss_id}/edit", status_code=303)


@router.get(
    "/map-images/{image_id}",
    dependencies=[Depends(require_officer)],
)
async def boss_map_image(
    image_id: int,
    session: AsyncSession = Depends(get_session),
) -> Response:
    image = await session.get(BossMapImage, image_id)
    if image is None:
        raise HTTPException(status_code=404, detail="No such map image")
    return Response(content=image.image, media_type=image.content_type)


@router.get(
    "/position-windows/{window_id}/calibration-sample", response_class=HTMLResponse
)
async def position_window_calibration_sample(
    request: Request,
    window_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    """Renders the drag/zoom calibration control for a BossPositionWindow against the most
    recently ingested pull that reached it, so officers can line up the map image here in
    /settings/ against real dots without needing to find and open that pull in /logs/ first.
    """
    window = await session.scalar(
        select(BossPositionWindow)
        .where(BossPositionWindow.id == window_id)
        .options(selectinload(BossPositionWindow.map_image))
    )
    if window is None:
        raise HTTPException(status_code=404, detail="Position window not found")

    capture = None
    example_pull = None
    if window.map_image_id is not None:
        row = (
            await session.execute(
                select(
                    FightPositionCapture, Fight.pull_number, WarcraftLogsReport.title
                )
                .join(Fight, Fight.id == FightPositionCapture.fight_id)
                .join(WarcraftLogsReport, WarcraftLogsReport.id == Fight.report_id)
                .where(FightPositionCapture.window_id == window_id)
                .order_by(
                    WarcraftLogsReport.start_time.desc(), Fight.pull_number.desc()
                )
                .limit(1)
            )
        ).first()
        if row is not None:
            capture, pull_number, report_title = row
            example_pull = {"pull_number": pull_number, "report_title": report_title}

    return templates.TemplateResponse(
        "settings/_position_calibration.html",
        {
            "request": request,
            "user": user,
            "window": window,
            "capture": capture,
            "example_pull": example_pull,
            "samples_json": json.dumps(capture.samples) if capture else None,
            "bounding_box_json": json.dumps(window.bounding_box)
            if window.bounding_box
            else None,
        },
    )


@router.post(
    "/position-windows/{window_id}/recalibrate",
    dependencies=[Depends(require_officer)],
)
async def recalibrate_position_window(
    window_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    """Clears this window's fixed coordinate bounding box, so the next pull viewed re-derives
    one from its own observed movement and becomes the new fixed reference for every pull after
    that: for when the pull that originally set it turns out to have been unrepresentative
    (e.g. players stayed unusually clustered that pull).
    """
    window = await session.get(BossPositionWindow, window_id)
    if window is None:
        return RedirectResponse(url="/settings/", status_code=303)
    window.bounding_box = None
    await session.execute(
        delete(FightPositionCapture).where(FightPositionCapture.window_id == window_id)
    )
    await session.commit()
    return RedirectResponse(
        url=f"/settings/bosses/{window.boss_id}/edit", status_code=303
    )


@router.post(
    "/position-windows/{window_id}/delete",
    dependencies=[Depends(require_officer)],
)
async def delete_position_window(
    window_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    window = await session.get(BossPositionWindow, window_id)
    if window:
        boss_id = window.boss_id
        # Cached captures were fetched using this window's phase/offset config: deleting them
        # here (rather than relying only on the FK's ON DELETE CASCADE) means a same-named
        # window re-added later doesn't accidentally serve another config's stale samples.
        await session.execute(
            delete(FightPositionCapture).where(
                FightPositionCapture.window_id == window_id
            )
        )
        await session.delete(window)
        await session.commit()
        return RedirectResponse(url=f"/settings/bosses/{boss_id}/edit", status_code=303)
    return RedirectResponse(url="/settings/", status_code=303)


# ── Mounts (standalone) ───────────────────────────────────────────────────────


@router.get("/mounts/search")
async def search_mounts(
    q: str = Query(..., min_length=2),
    user: dict = Depends(require_officer),
) -> JSONResponse:
    credentials = b64encode(
        f"{settings.bnet_client_id}:{settings.bnet_client_secret}".encode()
    ).decode()
    async with httpx.AsyncClient(timeout=10) as client:
        token_resp = await client.post(
            "https://oauth.battle.net/token",
            headers={"Authorization": f"Basic {credentials}"},
            data={"grant_type": "client_credentials"},
        )
        token_resp.raise_for_status()
        token = token_resp.json()["access_token"]

        index_resp = await client.get(
            f"https://{settings.bnet_region}.api.blizzard.com/data/wow/mount/index",
            params={"namespace": f"static-{settings.bnet_region}", "locale": "en_US"},
            headers={"Authorization": f"Bearer {token}"},
        )

    index_resp.raise_for_status()
    needle = q.lower()
    results = [
        {"id": m["id"], "name": m["name"]}
        for m in index_resp.json().get("mounts", [])
        if needle in m["name"].lower()
    ]
    results.sort(key=lambda r: r["name"])
    return JSONResponse(results)


@router.post("/mounts")
async def create_mount(
    name: str = Form(...),
    drops_per_kill: int = Form(3),
    blizzard_mount_id: str | None = Form(None),
    order: int = Form(0),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    session.add(
        Mount(
            name=name,
            drops_per_kill=drops_per_kill,
            blizzard_mount_id=int(blizzard_mount_id) if blizzard_mount_id else None,
            order=order,
        )
    )
    await session.commit()
    return RedirectResponse(url="/settings/", status_code=303)


@router.post("/mounts/{mount_id}/edit")
async def update_mount(
    mount_id: int,
    name: str = Form(...),
    drops_per_kill: int = Form(3),
    blizzard_mount_id: str | None = Form(None),
    order: int = Form(0),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    mount = await session.get(Mount, mount_id)
    if mount:
        mount.name = name
        mount.drops_per_kill = drops_per_kill
        mount.blizzard_mount_id = int(blizzard_mount_id) if blizzard_mount_id else None
        mount.order = order
        await session.commit()
    return RedirectResponse(url="/settings/", status_code=303)


@router.post("/mounts/{mount_id}/delete")
async def delete_mount(
    mount_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    mount = await session.get(Mount, mount_id)
    if mount:
        try:
            await session.delete(mount)
            await session.commit()
        except IntegrityError:
            await session.rollback()
            return RedirectResponse(
                url=_err(
                    "/settings/", "Cannot delete: mount has raider status records"
                ),
                status_code=303,
            )
    return RedirectResponse(url="/settings/", status_code=303)


# ── Vault reminder overrides (bot/cogs/vault_reminders.py) ────────────────────


@router.post("/roster/{raider_id}/vault-flags", response_model=None)
async def update_vault_flags(
    raider_id: int,
    vault_mplus_done: str = Form(""),
    vault_fully_done: str = Form(""),
    vault_crests_done: str = Form(""),
    fragment: str = Form(""),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse | JSONResponse:
    raider = await session.get(Raider, raider_id)
    if raider is None:
        raise HTTPException(status_code=404, detail="Raider not found")
    raider.vault_mplus_done = bool(vault_mplus_done)
    raider.vault_fully_done = bool(vault_fully_done)
    raider.vault_crests_done = bool(vault_crests_done)
    await session.commit()
    if fragment:
        html = templates.get_template(
            "settings/_vault_row.html"
        ).module.render_vault_row(raider, CLASS_COLORS)
        return JSONResponse({"html": html})
    return RedirectResponse(url="/settings/", status_code=303)


_MPLUS_MESSAGE_PLACEHOLDERS = {
    "mplus_slots_required": 0,
    "mplus_done": 0,
    "mplus_required": 0,
    "mplus_missing": 0,
}
_OPTIONS_MESSAGE_PLACEHOLDERS = {
    "options_target": 0,
    "options_done": 0,
    "options_missing": 0,
}
_CREST_MESSAGE_PLACEHOLDERS = {
    "myth_missing": 0,
}


def _validate_message_template(template: str, allowed_placeholders: dict) -> str | None:
    """Renders `template` against dummy values for every placeholder it's allowed to use, so an
    officer typo (unknown `{name}`, unmatched brace) is caught at edit time instead of blowing up
    bot/cogs/vault_reminders.py's send loop for every raider on the next Tuesday run. Returns an
    error message, or None if the template is valid.
    """
    try:
        template.format(**allowed_placeholders)
    except (KeyError, IndexError, ValueError) as exc:
        return f"Invalid message template ({exc}). Check for a typo in a {{placeholder}} name."
    return None


@router.post("/vault-config/mplus-message", response_model=None)
async def update_vault_mplus_message(
    vault_mplus_reminder_message: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    error = _validate_message_template(
        vault_mplus_reminder_message, _MPLUS_MESSAGE_PLACEHOLDERS
    )
    if error:
        return RedirectResponse(url=_err("/settings/", error), status_code=303)
    app_settings = await get_app_settings(session)
    app_settings.vault_mplus_reminder_message = vault_mplus_reminder_message
    await session.commit()
    return RedirectResponse(url="/settings/", status_code=303)


@router.post("/vault-config/options-message", response_model=None)
async def update_vault_options_message(
    vault_options_reminder_message: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    error = _validate_message_template(
        vault_options_reminder_message, _OPTIONS_MESSAGE_PLACEHOLDERS
    )
    if error:
        return RedirectResponse(url=_err("/settings/", error), status_code=303)
    app_settings = await get_app_settings(session)
    app_settings.vault_options_reminder_message = vault_options_reminder_message
    await session.commit()
    return RedirectResponse(url="/settings/", status_code=303)


@router.post("/vault-config/crest-message", response_model=None)
async def update_vault_crest_message(
    vault_crest_reminder_message: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    error = _validate_message_template(
        vault_crest_reminder_message, _CREST_MESSAGE_PLACEHOLDERS
    )
    if error:
        return RedirectResponse(url=_err("/settings/", error), status_code=303)
    app_settings = await get_app_settings(session)
    app_settings.vault_crest_reminder_message = vault_crest_reminder_message
    await session.commit()
    return RedirectResponse(url="/settings/", status_code=303)


@router.post("/vault-mplus-slots-required", response_model=None)
async def update_vault_mplus_slots_required(
    vault_mplus_slots_required: int = Form(...),
    fragment: str = Form(""),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse | JSONResponse:
    """Auto-saves on change (see settings/index.html's Vault tab), same pattern as the
    per-raider toggles below: unlike the message templates, there's nothing here worth batching
    behind an explicit Save button.
    """
    if not 0 <= vault_mplus_slots_required <= MAX_MPLUS_SLOTS_REQUIRED:
        raise HTTPException(status_code=400, detail="Invalid M+ slots required value")

    app_settings = await get_app_settings(session)
    app_settings.vault_mplus_slots_required = vault_mplus_slots_required
    await session.commit()
    if fragment:
        html = templates.get_template(
            "settings/_vault_mplus_slots_select.html"
        ).module.render_vault_mplus_slots_select(
            vault_mplus_slots_required, MAX_MPLUS_SLOTS_REQUIRED
        )
        return JSONResponse({"html": html})
    return RedirectResponse(url="/settings/", status_code=303)


# ── Ability Display Names (Summary tab only, per-boss) ────────────────────────


@router.post(
    "/bosses/{boss_id}/display-names",
    dependencies=[Depends(require_officer)],
)
async def create_ability_display_name(
    boss_id: int,
    ability_id: int = Form(...),
    display_name: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    boss = await session.get(Boss, boss_id)
    if boss is None:
        return RedirectResponse(url="/settings/", status_code=303)
    # Re-resolve the icon from the boss's own ingested caches by ability_id --
    # _lookup_boss_ability only matches by name, and the search result already gave us the id.
    # Checks damage_ability_names (and, failing that, death_only_ability_names) first since most
    # display names are for damage-causing/killing abilities, then falls back to
    # debuff_ability_names for a debuff-only ability (e.g. one only flaggable as heal_absorb),
    # then finally boss_cast_ability_names for a cast-only "boss timer" ability with no
    # damage/debuff footprint at all.
    icon = await _lookup_boss_ability_icon_by_id(
        session,
        boss.name,
        "damage_ability_names",
        ability_id,
        also_check_death_only=True,
    )
    if icon is None:
        icon = await _lookup_boss_ability_icon_by_id(
            session, boss.name, "debuff_ability_names", ability_id
        )
    if icon is None:
        icon = await _lookup_boss_ability_icon_by_id(
            session, boss.name, "boss_cast_ability_names", ability_id
        )
    session.add(
        AbilityDisplayName(
            boss_id=boss_id, ability_id=ability_id, display_name=display_name, icon=icon
        )
    )
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        return RedirectResponse(
            url=_err(
                f"/settings/bosses/{boss_id}/edit",
                "That ability already has a display name for this boss",
            ),
            status_code=303,
        )
    return RedirectResponse(url=f"/settings/bosses/{boss_id}/edit", status_code=303)


@router.post(
    "/display-names/{entry_id}/edit",
    dependencies=[Depends(require_officer)],
)
async def edit_ability_display_name(
    entry_id: int,
    display_name: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    entry = await session.get(AbilityDisplayName, entry_id)
    if entry is None:
        return RedirectResponse(url="/settings/", status_code=303)
    entry.display_name = display_name
    await session.commit()
    return RedirectResponse(
        url=f"/settings/bosses/{entry.boss_id}/edit", status_code=303
    )


@router.post(
    "/display-names/{entry_id}/delete",
    dependencies=[Depends(require_officer)],
)
async def delete_ability_display_name(
    entry_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    entry = await session.get(AbilityDisplayName, entry_id)
    if entry:
        boss_id = entry.boss_id
        await session.delete(entry)
        await session.commit()
        return RedirectResponse(url=f"/settings/bosses/{boss_id}/edit", status_code=303)
    return RedirectResponse(url="/settings/", status_code=303)


# ── Required Buff Groups (checked by /logs/'s Buffs tab) ───────────────────────


def _parse_buff_group_scope(scope: str) -> tuple[int | None, int | None]:
    """Parses the Buff Group form's single scope dropdown into (boss_id, tier_id). The dropdown
    mixes individual bosses (value `boss:<id>`) and whole raids (value `tier:<id>`) in one list
    per the user's own suggestion, rather than a separate boss/raid picker, since an officer
    thinks of the choice as "which boss or raid" rather than two different kinds of scope.
    """
    if not scope:
        return None, None
    kind, _, raw_id = scope.partition(":")
    if kind == "boss":
        return int(raw_id), None
    if kind == "tier":
        return None, int(raw_id)
    return None, None


@router.post("/buff-groups")
async def create_buff_group(
    background_tasks: BackgroundTasks,
    label: str = Form(...),
    ability_ids: str = Form(...),
    scope: str = Form(""),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    boss_id, tier_id = _parse_buff_group_scope(scope)
    session.add(
        RequiredBuffGroup(
            label=label,
            ability_ids=_parse_ability_ids(ability_ids),
            boss_id=boss_id,
            tier_id=tier_id,
        )
    )
    await session.commit()
    # Retroactively applies this group to every already-ingested pull with buff_tables captured
    # (real-time, no WCL calls -- see bot/wcl_reanalyze.py), same trigger TrackedAbility CRUD
    # already uses.
    background_tasks.add_task(spawn_reanalyze_subprocess, current_season_only=True)
    return RedirectResponse(url="/settings/", status_code=303)


@router.post("/buff-groups/{group_id}/edit")
async def update_buff_group(
    background_tasks: BackgroundTasks,
    group_id: int,
    label: str = Form(...),
    ability_ids: str = Form(...),
    scope: str = Form(""),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    group = await session.get(RequiredBuffGroup, group_id)
    if group:
        boss_id, tier_id = _parse_buff_group_scope(scope)
        group.label = label
        group.ability_ids = _parse_ability_ids(ability_ids)
        group.boss_id = boss_id
        group.tier_id = tier_id
        await session.commit()
        background_tasks.add_task(spawn_reanalyze_subprocess, current_season_only=True)
    return RedirectResponse(url="/settings/", status_code=303)


@router.post("/buff-groups/{group_id}/delete")
async def delete_buff_group(
    background_tasks: BackgroundTasks,
    group_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    group = await session.get(RequiredBuffGroup, group_id)
    if group:
        await session.delete(group)
        await session.commit()
        background_tasks.add_task(spawn_reanalyze_subprocess, current_season_only=True)
    return RedirectResponse(url="/settings/", status_code=303)


def _parse_ability_ids(raw: str) -> list[int]:
    return [int(part.strip()) for part in raw.split(",") if part.strip()]


# ── Required Enchants (checked by /logs/'s Buffs tab) ───────────────────────


@router.post("/required-enchants")
async def create_required_enchant(
    slot: str = Form(...),
    rank2_enchant_ids: str = Form(...),
    rank1_enchant_ids: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    session.add(
        RequiredEnchant(
            slot=slot,
            rank2_enchant_ids=_parse_ability_ids(rank2_enchant_ids),
            rank1_enchant_ids=_parse_ability_ids(rank1_enchant_ids),
        )
    )
    await session.commit()
    return RedirectResponse(url="/settings/", status_code=303)


@router.post("/required-enchants/{enchant_id}/edit")
async def update_required_enchant(
    enchant_id: int,
    slot: str = Form(...),
    rank2_enchant_ids: str = Form(...),
    rank1_enchant_ids: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    enchant = await session.get(RequiredEnchant, enchant_id)
    if enchant:
        enchant.slot = slot
        enchant.rank2_enchant_ids = _parse_ability_ids(rank2_enchant_ids)
        enchant.rank1_enchant_ids = _parse_ability_ids(rank1_enchant_ids)
        await session.commit()
    return RedirectResponse(url="/settings/", status_code=303)


@router.post("/required-enchants/{enchant_id}/delete")
async def delete_required_enchant(
    enchant_id: int, session: AsyncSession = Depends(get_session)
) -> RedirectResponse:
    enchant = await session.get(RequiredEnchant, enchant_id)
    if enchant:
        await session.delete(enchant)
        await session.commit()
    return RedirectResponse(url="/settings/", status_code=303)


# ── Droptimizer Consumable Options ────────────────────────────────────────────


@router.post("/droptimizer-consumable-options")
async def create_droptimizer_consumable_option(
    kind: str = Form(...),
    label: str = Form(...),
    slug: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    session.add(DroptimizerConsumableOption(kind=kind, label=label, slug=slug))
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        return RedirectResponse(
            url=_err("/settings/", f"A {kind} with slug {slug!r} already exists"),
            status_code=303,
        )
    return RedirectResponse(url="/settings/", status_code=303)


@router.post("/droptimizer-consumable-options/{option_id}/edit")
async def update_droptimizer_consumable_option(
    option_id: int,
    kind: str = Form(...),
    label: str = Form(...),
    slug: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    option = await session.get(DroptimizerConsumableOption, option_id)
    if option:
        option.kind = kind
        option.label = label
        option.slug = slug
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            return RedirectResponse(
                url=_err("/settings/", f"A {kind} with slug {slug!r} already exists"),
                status_code=303,
            )
    return RedirectResponse(url="/settings/", status_code=303)


@router.post("/droptimizer-consumable-options/{option_id}/delete")
async def delete_droptimizer_consumable_option(
    option_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    option = await session.get(DroptimizerConsumableOption, option_id)
    if option is None:
        return RedirectResponse(url="/settings/", status_code=303)
    in_use = await session.scalar(
        select(DroptimizerConsumablePreset.id).where(
            (DroptimizerConsumablePreset.flask_id == option_id)
            | (DroptimizerConsumablePreset.food_id == option_id)
            | (DroptimizerConsumablePreset.potion_id == option_id)
        )
    )
    if in_use is not None:
        return RedirectResponse(
            url=_err(
                "/settings/",
                f"Can't delete {option.label}: still used by a consumable preset",
            ),
            status_code=303,
        )
    await session.delete(option)
    await session.commit()
    return RedirectResponse(url="/settings/", status_code=303)


# ── Droptimizer Consumable Presets ────────────────────────────────────────────


def _preset_option_id(raw: str) -> int | None:
    return int(raw) if raw.strip() else None


@router.post("/droptimizer-consumables")
async def create_droptimizer_consumable_preset(
    wow_class: str = Form(...),
    spec: str = Form(...),
    flask_id: str = Form(""),
    food_id: str = Form(""),
    potion_id: str = Form(""),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    session.add(
        DroptimizerConsumablePreset(
            wow_class=wow_class,
            spec=spec,
            flask_id=_preset_option_id(flask_id),
            food_id=_preset_option_id(food_id),
            potion_id=_preset_option_id(potion_id),
        )
    )
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        return RedirectResponse(
            url=_err("/settings/", f"A preset for {wow_class} {spec} already exists"),
            status_code=303,
        )
    return RedirectResponse(url="/settings/", status_code=303)


@router.post("/droptimizer-consumables/{preset_id}/edit")
async def update_droptimizer_consumable_preset(
    preset_id: int,
    wow_class: str = Form(...),
    spec: str = Form(...),
    flask_id: str = Form(""),
    food_id: str = Form(""),
    potion_id: str = Form(""),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    preset = await session.get(DroptimizerConsumablePreset, preset_id)
    if preset:
        preset.wow_class = wow_class
        preset.spec = spec
        preset.flask_id = _preset_option_id(flask_id)
        preset.food_id = _preset_option_id(food_id)
        preset.potion_id = _preset_option_id(potion_id)
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            return RedirectResponse(
                url=_err(
                    "/settings/", f"A preset for {wow_class} {spec} already exists"
                ),
                status_code=303,
            )
    return RedirectResponse(url="/settings/", status_code=303)


@router.post("/droptimizer-consumables/{preset_id}/delete")
async def delete_droptimizer_consumable_preset(
    preset_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    preset = await session.get(DroptimizerConsumablePreset, preset_id)
    if preset:
        await session.delete(preset)
        await session.commit()
    return RedirectResponse(url="/settings/", status_code=303)


# ── SimC Talent Presets ───────────────────────────────────────────────────────


@router.post("/simc-talent-presets")
async def create_simc_talent_preset(
    wow_class: str = Form(...),
    spec: str = Form(...),
    talent_string: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    session.add(
        SimcTalentPreset(
            wow_class=wow_class, spec=spec, talent_string=talent_string.strip()
        )
    )
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        return RedirectResponse(
            url=_err(
                "/settings/", f"A talent preset for {wow_class} {spec} already exists"
            ),
            status_code=303,
        )
    return RedirectResponse(url="/settings/", status_code=303)


@router.post("/simc-talent-presets/{preset_id}/edit")
async def update_simc_talent_preset(
    preset_id: int,
    wow_class: str = Form(...),
    spec: str = Form(...),
    talent_string: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    preset = await session.get(SimcTalentPreset, preset_id)
    if preset:
        preset.wow_class = wow_class
        preset.spec = spec
        preset.talent_string = talent_string.strip()
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            return RedirectResponse(
                url=_err(
                    "/settings/",
                    f"A talent preset for {wow_class} {spec} already exists",
                ),
                status_code=303,
            )
    return RedirectResponse(url="/settings/", status_code=303)


@router.post("/simc-talent-presets/{preset_id}/delete")
async def delete_simc_talent_preset(
    preset_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    preset = await session.get(SimcTalentPreset, preset_id)
    if preset:
        await session.delete(preset)
        await session.commit()
    return RedirectResponse(url="/settings/", status_code=303)


# ── Droptimizer Crafted Stats Presets ─────────────────────────────────────────


@router.post("/droptimizer-crafted-stats")
async def create_droptimizer_crafted_stats_preset(
    wow_class: str = Form(...),
    spec: str = Form(...),
    preferred_stats: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    if preferred_stats not in PREFERRED_STATS_OPTIONS:
        return RedirectResponse(
            url=_err(
                "/settings/", f"Unknown preferred stats option {preferred_stats!r}"
            ),
            status_code=303,
        )
    session.add(
        DroptimizerCraftedStatsPreset(
            wow_class=wow_class, spec=spec, preferred_stats=preferred_stats
        )
    )
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        return RedirectResponse(
            url=_err(
                "/settings/",
                f"A crafted stats preset for {wow_class} {spec} already exists",
            ),
            status_code=303,
        )
    return RedirectResponse(url="/settings/", status_code=303)


@router.post("/droptimizer-crafted-stats/{preset_id}/edit")
async def update_droptimizer_crafted_stats_preset(
    preset_id: int,
    wow_class: str = Form(...),
    spec: str = Form(...),
    preferred_stats: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    if preferred_stats not in PREFERRED_STATS_OPTIONS:
        return RedirectResponse(
            url=_err(
                "/settings/", f"Unknown preferred stats option {preferred_stats!r}"
            ),
            status_code=303,
        )
    preset = await session.get(DroptimizerCraftedStatsPreset, preset_id)
    if preset:
        preset.wow_class = wow_class
        preset.spec = spec
        preset.preferred_stats = preferred_stats
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            return RedirectResponse(
                url=_err(
                    "/settings/",
                    f"A crafted stats preset for {wow_class} {spec} already exists",
                ),
                status_code=303,
            )
    return RedirectResponse(url="/settings/", status_code=303)


@router.post("/droptimizer-crafted-stats/{preset_id}/delete")
async def delete_droptimizer_crafted_stats_preset(
    preset_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    preset = await session.get(DroptimizerCraftedStatsPreset, preset_id)
    if preset:
        await session.delete(preset)
        await session.commit()
    return RedirectResponse(url="/settings/", status_code=303)


# ── Tracked Abilities (class cooldowns + universal consumables) ──────────────


@router.get("/tracked-abilities/search")
async def search_tracked_abilities(
    q: str = Query(..., min_length=2),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> JSONResponse:
    """Search ability names that have actually appeared in our own ingested logs (Casts
    events), rather than requiring officers to type/guess the exact WCL spelling.
    """
    result = await session.execute(
        text(
            """
            SELECT DISTINCT
                elem->>'ability_name' AS name,
                elem->>'ability_icon' AS icon,
                (elem->>'abilityGameID')::int AS ability_id
            FROM fight_raw_events, jsonb_array_elements(casts::jsonb) AS elem
            WHERE elem->>'ability_name' ILIKE :q
            ORDER BY name
            LIMIT 30
            """
        ),
        {"q": f"%{q}%"},
    )
    return JSONResponse(
        [
            {"name": row.name, "icon": row.icon, "ability_id": row.ability_id}
            for row in result
        ]
    )


@router.get("/tracked-abilities/class-casts")
async def class_casts(
    wow_class: str = Query(...),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> JSONResponse:
    """Every ability known for `wow_class` that isn't already tracked for that class: either
    actually cast in our ingested logs, or known from AbilityCooldownExport (addon/Blizzard
    talent data) but not logged yet: so an officer can browse and categorize instead of
    guessing names (see bot.tracked_abilities.browse_class_abilities).
    """
    existing_names = set(
        await session.scalars(
            select(TrackedAbility.name).where(TrackedAbility.wow_class == wow_class)
        )
    )
    results = await browse_class_abilities(session, wow_class, existing_names)
    return JSONResponse(results)


@router.post(
    "/tracked-abilities/bulk",
    dependencies=[Depends(require_officer)],
)
async def bulk_create_tracked_abilities(
    background_tasks: BackgroundTasks,
    wow_class: str = Form(...),
    kind: str = Form(...),
    names: list[str] = Form(...),
    cooldown_seconds: list[str] = Form(...),
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    """Adds several class cooldowns at once (one wow_class/kind shared across all of them, but
    each with its own cooldown), for the "browse casts by class" picker's multi-select: avoids
    re-submitting the single-add form one ability at a time when categorizing a whole kit.
    `names` and `cooldown_seconds` are rendered as paired form fields in the same DOM order on
    the client, so they line up positionally here; a blank cooldown is left unset, same as a
    single manual add with the field cleared.

    Returns each created ability's rendered card HTML (from the same
    `_tracked_ability_card.html` macro `settings/index.html` uses for its initial render) rather
    than redirecting, so the browse picker's JS can drop new cards straight into the Class
    Cooldowns grid without a full-page reload: that reload would otherwise reset the class
    dropdown and clear whatever else was still being browsed.
    """
    card_template = templates.get_template("settings/_tracked_ability_card.html")
    created = []
    skipped = []
    for name, cooldown_raw in zip(names, cooldown_seconds):
        ability_id, icon = await lookup_ability(session, name)
        cooldown = (
            int(cooldown_raw)
            if cooldown_raw.strip()
            else await lookup_exported_cooldown(session, name)
        )
        ability = TrackedAbility(
            name=name,
            wow_class=wow_class,
            kind=kind,
            cooldown_seconds=cooldown,
            ability_id=ability_id,
            icon=icon,
        )
        session.add(ability)
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            skipped.append(name)
            continue
        await session.refresh(ability)
        html = card_template.module.render_card(
            ability, CLASS_COLORS, KIND_LABELS_CD, WOW_CLASSES
        )
        created.append({"wow_class": wow_class, "html": html})
    background_tasks.add_task(spawn_reanalyze_subprocess, current_season_only=True)
    return JSONResponse({"created": created, "skipped": skipped})


@router.post(
    "/tracked-abilities/import-cooldowns",
    dependencies=[Depends(require_officer)],
)
async def import_cooldowns(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    """Stores every spellID/name/cooldown/class/spec entry from an uploaded WoW addon
    SavedVariables file (see bot/tracked_abilities.py:parse_cooldown_export) in
    AbilityCooldownExport, regardless of whether that ability is tracked yet: real base
    cooldowns are read from the game client this way instead of typed in from memory. Also
    immediately backfills cooldown_seconds and ability_id on any already-tracked ability that
    matches by name (see backfill_tracked_abilities); abilities added later auto-fill from the
    stored export (see lookup_exported_cooldown, bot.wcl_reanalyze.lookup_ability), so the
    export doesn't need re-uploading. The same AbilityCooldownExport table and backfill also
    gets populated automatically for every class/spec by the nightly Blizzard talent-cooldown
    sync (bot.wcl_talents.sync_talent_nodes): this upload is mainly useful now as a supplement
    for base/innate abilities that aren't part of the modern talent tree.
    """
    contents = (await file.read()).decode("utf-8", errors="replace")
    abilities_by_id = parse_cooldown_export(contents)
    if not abilities_by_id:
        return RedirectResponse(
            url=_err("/settings/", "No cooldown entries found in that file"),
            status_code=303,
        )

    await store_cooldown_export(session, abilities_by_id)
    updated = await backfill_tracked_abilities(session)
    await session.commit()

    message = f"Stored {len(abilities_by_id)} ability cooldowns from export"
    if updated:
        message += f", updated {len(updated)} already-tracked abilities"
        background_tasks.add_task(spawn_reanalyze_subprocess, current_season_only=True)
    return RedirectResponse(url=_err("/settings/", message), status_code=303)


@router.post(
    "/tracked-abilities",
    dependencies=[Depends(require_officer)],
)
async def create_tracked_ability(
    background_tasks: BackgroundTasks,
    name: str = Form(...),
    kind: str = Form(...),
    wow_class: str = Form(""),
    cooldown_seconds: int | None = Form(None),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    ability_id, icon = await lookup_ability(session, name)
    if cooldown_seconds is None:
        cooldown_seconds = await lookup_exported_cooldown(session, name)
    session.add(
        TrackedAbility(
            name=name,
            wow_class=wow_class or None,
            kind=kind,
            cooldown_seconds=cooldown_seconds,
            ability_id=ability_id,
            icon=icon,
        )
    )
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        return RedirectResponse(
            url=_err("/settings/", f"{name} is already tracked for that class"),
            status_code=303,
        )
    # Re-applies the new ability to already-ingested pulls (no WCL API calls), not just future
    # ingests: otherwise an officer adding one wouldn't see it on any pull logged before today.
    background_tasks.add_task(spawn_reanalyze_subprocess, current_season_only=True)
    return RedirectResponse(url="/settings/", status_code=303)


@router.post(
    "/tracked-abilities/{tracked_ability_id}/edit",
    dependencies=[Depends(require_officer)],
)
async def update_tracked_ability(
    background_tasks: BackgroundTasks,
    tracked_ability_id: int,
    name: str = Form(...),
    kind: str = Form(...),
    wow_class: str = Form(""),
    cooldown_seconds: int | None = Form(None),
    fragment: bool = Form(False),
    session: AsyncSession = Depends(get_session),
) -> Response:
    """`fragment=1` (only used by the Class Cooldowns grid's per-card edit form, see
    settings/_tracked_ability_card.html) returns the freshly-rendered card as JSON instead of
    redirecting, so the browser can patch just that card in place: a full-page reload would
    otherwise reset the "browse casts by class" picker above it. The consumables list still uses
    the plain redirect (full-page swap via the shared data-fetch pattern), since it doesn't have
    that picker state to preserve.
    """
    tracked_ability = await session.get(TrackedAbility, tracked_ability_id)
    if tracked_ability:
        tracked_ability.name = name
        tracked_ability.kind = kind
        tracked_ability.wow_class = wow_class or None
        tracked_ability.cooldown_seconds = cooldown_seconds
        tracked_ability.ability_id, tracked_ability.icon = await lookup_ability(
            session, name
        )
        await session.commit()
        background_tasks.add_task(spawn_reanalyze_subprocess, current_season_only=True)
    if fragment:
        if not tracked_ability:
            return JSONResponse({"error": "not found"}, status_code=404)
        card_template = templates.get_template("settings/_tracked_ability_card.html")
        html = card_template.module.render_card(
            tracked_ability, CLASS_COLORS, KIND_LABELS_CD, WOW_CLASSES
        )
        return JSONResponse({"wow_class": tracked_ability.wow_class, "html": html})
    return RedirectResponse(url="/settings/", status_code=303)


@router.post(
    "/tracked-abilities/{tracked_ability_id}/delete",
    dependencies=[Depends(require_officer)],
)
async def delete_tracked_ability(
    background_tasks: BackgroundTasks,
    tracked_ability_id: int,
    fragment: bool = Form(False),
    session: AsyncSession = Depends(get_session),
) -> Response:
    """See update_tracked_ability above for what `fragment=1` changes and why."""
    tracked_ability = await session.get(TrackedAbility, tracked_ability_id)
    if tracked_ability:
        await session.delete(tracked_ability)
        await session.commit()
        background_tasks.add_task(spawn_reanalyze_subprocess, current_season_only=True)
    if fragment:
        return JSONResponse({"removed": True})
    return RedirectResponse(url="/settings/", status_code=303)
