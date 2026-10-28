"""Drives Raidbots' Droptimizer web UI with a headless browser (Playwright) to start a Droptimizer
run, since Raidbots has no API to submit one (see bot/raidbots_client.py): only officers
clicking "Run Droptimizer" on raidbots.com can start a real one.

Purely paste-driven: every submission pastes an already-built SimC profile string for a real
roster raider into Raidbots' "SimC Addon" input tab (submit_paste_job) rather than looking a
character up by name/realm through Raidbots' own armory
integration: the armory flow this module used to also support (submit_job) was removed once
scripts/run_raidbots_sims.py started generating raider profiles itself (shared/simc_profile.py,
sourced from RaiderCurrentGear/Raider.race/Raider.level, all synced every 2 hours), since that
lets us pick which spec gets simmed via Raider.sim_spec instead of trusting whatever Raidbots'
armory lookup reports as the character's live active_spec (which can be a stale off-spec). This also
means neither this module nor its caller ever needs a live Blizzard call at sim-submission time.

Experimental: this module has no DB access and is the only place that talks to Raidbots' UI, so
it (plus scripts/run_raidbots_sims.py, which calls it) can be deleted outright if this turns out
unreliable or against Raidbots' terms of service, with nothing elsewhere depending on it.

Raidbots' Droptimizer form is a React app with no server-rendered `<option>`/`<select>`
elements for "Upgrade up to" (it's a react-select combobox) and no `<label for>` association
(labels wrap their input directly instead): selectors below were derived by loading the live
form and inspecting its rendered DOM/network responses (real `<input name="...">` attributes,
not CSS classes, since Raidbots' own class names are hashed/unstable across their deploys), not
guessed from the visible UI alone. Still worth a spot check against a single raider/profile
(run_droptimizer_sim) after any Raidbots UI change before trusting a full run.

Confirmed live: Fight Style ("Patchwerk"), Number of Bosses ("1 Boss"), and Fight Length
("5 minutes") already match what we want as Raidbots' own defaults, so this module never touches
them: `_verify_sim_defaults` just sanity-checks that summary text still reads that way, so a
future Raidbots default change fails loudly instead of silently simming under the wrong settings.
Likewise "Include Catalyst Items" defaults on and "Include Off-Spec Items" defaults off already;
only "Upgrade up to" and "Upgrade All Equipped Gear to the Same Level" need to be set.

Confirmed real (by submitting two runs ~7s apart and watching both report pages progress
independently at once, each "running at 1x power (32 dedicated CPU cores)") that Raidbots does
NOT restrict a non-premium account to one run at a time: submitting a second run while a first
is still processing is accepted and runs genuinely in parallel, not queued behind it. So
scripts/run_raidbots_sims.py submits runs in capped batches (MAX_CONCURRENT_SUBMISSIONS) with a
short stagger between each submission, rather than fully waiting out one raider's run before
starting the next: the cap exists as a courtesy limit on a free community tool, not because
Raidbots enforces one. web/routers/admin.py still refuses to start a second *button-triggered
run* while one is in progress, purely to stop two invocations of this script from racing each
other and double-submitting the same raiders.
"""

import asyncio
import logging
import re
from dataclasses import dataclass

import httpx
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Locator, Page, TimeoutError as PlaywrightTimeoutError

from bot.raidbots_client import REPORT_ID_RE
from shared.models import DroptimizerConsumablePreset

log = logging.getLogger(__name__)

# Raidbots' source tile label for the current season's raid instances (see the "Choose a
# source" tile grid on the Droptimizer form): update when a new raid tier releases and gets
# its own tile. Confirmed real for Season 2: both of the season's raids are already folded into
# this one combined tile (unlike Season 1, where the newest raid needed its own separate tile/
# job until Raidbots merged it in), and selecting it now reveals its own "RAID DIFFICULTY" tile
# grid (see RAID_MYTHIC_JOB/RAID_HEROIC_JOB) rather than reaching the "Upgrade up to" dropdown
# directly.
RAID_SOURCE_LABEL = "Season 2 Raids"
PROFESSION_SOURCE_LABEL = "Epic Profession Items"
MPLUS_SOURCE_LABEL = "Mythic+ Dungeons"

# The 12 option labels of the "Preferred Stats" react-select combobox shown only on the Epic
# Profession Items panel (crafted gear's selectable 2-of-3 secondary stats): confirmed live by
# opening the combobox with a headless browser and reading its rendered option list; not
# officer-managed like DroptimizerConsumableOption since this set is small and fixed by
# Raidbots' own UI, not game data that changes over time. Defaults to "Crit/Haste" with no
# selection made.
PREFERRED_STATS_OPTIONS = [
    "Crit/Haste",
    "Crit/Mastery",
    "Crit/Vers",
    "Haste/Crit",
    "Haste/Mastery",
    "Haste/Vers",
    "Mastery/Crit",
    "Mastery/Haste",
    "Mastery/Vers",
    "Vers/Crit",
    "Vers/Haste",
    "Vers/Mastery",
]

# The 8 current-season Mythic+ dungeon tile labels (see the "Dungeons" tile grid shown once
# "Mythic+ Dungeons" is selected as the source): Raidbots' own "All Dungeons" combined option
# requires Raidbots Premium (confirmed real: labeled "Requires Raidbots Premium" on the tile
# itself), so each dungeon has to be simmed individually instead of in one combined run. Update
# this list when the Mythic+ rotation changes.
MPLUS_DUNGEONS = [
    "Altar of Fangs",
    "Den of Nalorakk",
    "Kings' Rest",
    "Murder Row",
    "Ruby Life Pools",
    "Temple of Sethraliss",
    "The Blinding Vale",
    "Voidscar Arena",
]

# Sanity-checked (not set) against Raidbots' own "Simulation Options" summary text, which
# already defaults to exactly this: see the module docstring.
EXPECTED_SIM_SUMMARY = "Patchwerk, 1 Boss, 5 minutes"

# Droptimizer run + queue time on Raidbots can run several minutes; this is a ceiling, not an
# expected time.
RUN_TIMEOUT_MS = 15 * 60 * 1000
PAGE_LOAD_TIMEOUT_MS = 30 * 1000
REPORT_POLL_INTERVAL_SECONDS = 60

# Settle time either side of typing into the "Custom APL and SimC Options" box
# (_apply_consumable_preset): confirmed real via live report data that skipping this lets a
# race silently drop the whole edit on the first job of a fresh page, see that function's
# docstring for the full story.
CUSTOM_APL_SETTLE_MS = 3000

# Separate, more generous timeout for the post-click redirect to the queued report page --
# confirmed real that this step alone (not character load or form config, both consistently
# fast) starts occasionally missing PAGE_LOAD_TIMEOUT_MS once many other sims are already
# queued/running (e.g. late in a large batch submission), presumably because Raidbots' own
# server is busier at that point, not because anything on our end is slower.
QUEUE_CONFIRM_TIMEOUT_MS = 90 * 1000

# Confirmed real: Raidbots shows this instead of queuing a run when a source/dungeon selection
# has too few eligible items to build a sim (observed on a dungeon whose "Items to Sim" list had
# only a single already-equipped-or-better weapon for a given class/spec): an instant, genuine
# failure, not a timing issue, so it's raced against the normal queue-confirm redirect below
# rather than left to time out.
RAIDBOTS_WEIRD_ERROR_TEXT = (
    "Something weird happened, try clearing and re-entering your SimC input"
)

# A spec Raidbots genuinely supports that we still don't want DPS-simmed by policy: a
# single-target Patchwerk sim isn't a meaningful BIS check for a healer's actual role (see
# scripts/run_raidbots_sims.py's pre-emptive skip, checked against Raider.sim_spec + wow_class
# *before* a profile is even built: no live page to scrape now that spec is known upfront). The
# exact 7 healer specs in the game, unlike the raid roster, essentially never change, so a static
# name list is safe here.
#
# Augmentation Evoker deals almost no personal damage by design (its kit buffs other raid
# members' damage instead), so a solo Patchwerk sim's "personal dps" is a near-meaningless number
# for it too (confirmed real: an ingested Augmentation sim showed baseline dps ~14x lower than
# every swap candidate): it was excluded here for that reason at one point, but deliberately put
# back: unlike a healer spec, Augmentation has nowhere else to go (questionablyepic.com/live only
# covers the 7 healer specs, not Augmentation), so excluding it from both automations just made it
# disappear from gearing coverage entirely rather than moving it somewhere more meaningful. Still
# simmed via Raidbots, imperfect number and all, rather than not simmed at all.
NON_DPS_SPEC_NAMES = {
    "Restoration Druid",
    "Restoration Shaman",
    "Holy Priest",
    "Discipline Priest",
    "Holy Paladin",
    "Mistweaver Monk",
    "Preservation Evoker",
}


class SimFailedError(Exception):
    """Raised when a Droptimizer run doesn't reach a finished report page within
    RUN_TIMEOUT_MS, or the Raidbots UI doesn't behave as expected (a field couldn't be found/set,
    or its defaults no longer match EXPECTED_SIM_SUMMARY)."""


class NoDroptimizerCandidatesError(SimFailedError):
    """Raised when Raidbots' RAIDBOTS_WEIRD_ERROR_TEXT banner appears instead of queuing a run --
    confirmed real this happens when a source/dungeon selection has no upgrade candidates to
    offer (the raider already has the best possible item in every relevant slot from that
    source), not a genuine automation problem. A subclass of SimFailedError so existing
    `except SimFailedError` handling still catches it, while callers that want to distinguish
    "nothing to sim here" from a real failure (e.g. for clearer results display) can catch this
    specifically."""


class SimcProfileRejectedError(SimFailedError):
    """Raised when Raidbots shows SIMC_REJECTED_TEXT after submitting a pasted SimC profile --
    the profile itself is broken (e.g. a stale SimulationCraft default profile referencing a
    talent-gated buff no longer valid for its build), not an automation problem. A subclass of
    SimFailedError for the same reason as NoDroptimizerCandidatesError above."""


class NonDpsSpecError(SimFailedError):
    """Raised by the caller (scripts/run_raidbots_sims.py) when a raider's Raider.sim_spec
    matches NON_DPS_SPEC_NAMES: Raidbots can sim these specs fine, we just don't want a
    single-target DPS sim run against a healer's actual role, since personal damage isn't a
    meaningful BIS signal there. Checked before a profile is even built, so a non-DPS raider's job
    never opens a browser page at all: unlike the old armory-lookup flow, which had to load the
    character first to discover its live spec, this is a pure local check now that spec is known
    upfront. A subclass of SimFailedError for the same reason as NoDroptimizerCandidatesError
    above."""


class MissingSimSpecError(SimFailedError):
    """Raised by the caller (scripts/run_raidbots_sims.py) when a raider has no Raider.sim_spec
    set: a SimC profile can't be built without knowing which spec to sim as (see
    shared/simc_profile.py), and there's no armory lookup to fall back on anymore. A subclass of
    SimFailedError, treated as a benign skip (not a real failure) the same way
    NoDroptimizerCandidatesError/NonDpsSpecError are: the fix is an officer setting Sim Spec in
    /raid/'s Roster tab, not retrying."""


class MissingTalentPresetError(SimFailedError):
    """Raised by the caller (scripts/run_raidbots_sims.py) when no SimcTalentPreset exists for a
    raider's (wow_class, sim_spec): deliberately not a soft fallback, since a fully automated
    run would otherwise queue a real Droptimizer sim with no talents selected at all, silently
    wrong rather than failing. A subclass of SimFailedError, treated as a benign skip the same
    way MissingSimSpecError is: the fix is an officer adding a talent preset for that class/spec
    in /settings/'s Loot tab, not retrying."""


class GearUnchangedError(SimFailedError):
    """Raised by the caller (scripts/run_raidbots_sims.py) when a raider's current gear exactly
    matches shared.models.DroptimizerJobGearSnapshot's recorded signature for this job: the
    existing sim already reflects what's equipped, so resubmitting would just reproduce the same
    result for no reason. Checked before a profile is even built, so an unchanged raider's job
    never opens a browser page at all. A subclass of SimFailedError, treated as a benign skip the
    same way MissingSimSpecError is: there's nothing to fix, and retrying is a no-op until the
    raider's gear actually changes."""


BLANK_DROPTIMIZER_URL = "https://www.raidbots.com/simbot/droptimizer"

# Shown (in place of the source-selection tiles) when Raidbots actually simulates a pasted SimC
# profile and finds something wrong with it: confirmed real on a SimulationCraft default
# profile referencing a talent-gated buff no longer valid for its build this season. Distinct
# from RAIDBOTS_WEIRD_ERROR_TEXT (no upgrade candidates for an otherwise-valid character).
SIMC_REJECTED_TEXT = "SimulationCraft rejected this input"


@dataclass(frozen=True)
class DroptimizerJob:
    """One (source, dungeon, level) combination to sim. `key` is a short human-readable id used
    only for our own logging/results, not anything Raidbots itself understands.

    `tile_label` is an extra tile clicked after the source (and dungeon) tile but before the
    "Upgrade up to" dropdown becomes visible: confirmed real for Season 2 that this covers both
    `RAID_SOURCE_LABEL`'s own "RAID DIFFICULTY" grid (Mythic/Heroic) and `MPLUS_SOURCE_LABEL`'s
    own "GREAT VAULT" grid (`+10 Vault`, the only vault tile we sim) -- picking either kind of
    tile still reaches the normal upgrade-track flow afterward, unlike `level_label` below.

    `level_label` fixes the item level outright instead, removing the "Upgrade up to" dropdown
    from the DOM entirely (confirmed real): Epic Profession Items' item-level tile is the only
    remaining job shape that works this way this season.
    """

    key: str
    source_label: str
    dungeon_label: str | None = None
    tile_label: str | None = None
    level_label: str | None = None


RAID_MYTHIC_JOB = DroptimizerJob(
    key="raid-mythic", source_label=RAID_SOURCE_LABEL, tile_label="Mythic"
)
RAID_HEROIC_JOB = DroptimizerJob(
    key="raid-heroic", source_label=RAID_SOURCE_LABEL, tile_label="Heroic"
)
# Confirmed real for Season 2: Epic Profession Items now offers 3 item-level tiles (305/318/331)
# instead of the 2 separate catalyst tiers simmed before, but only the highest (331) is a
# meaningful BIS check, same as raid/M+ only ever simming their own highest track.
PROFESSION_JOB = DroptimizerJob(
    key="profession-331", source_label=PROFESSION_SOURCE_LABEL, level_label="331"
)
# Confirmed real for Season 2: the M+ "Voidforged (Myth)" catch-up tile is gone (same as raid's),
# leaving "+10 Vault" as the one Great Vault tile worth simming per dungeon.
MPLUS_JOBS = [
    DroptimizerJob(
        key=f"dungeon-{dungeon}-vault10",
        source_label=MPLUS_SOURCE_LABEL,
        dungeon_label=dungeon,
        tile_label="+10 Vault",
    )
    for dungeon in MPLUS_DUNGEONS
]
ALL_JOBS = [
    RAID_MYTHIC_JOB,
    RAID_HEROIC_JOB,
    PROFESSION_JOB,
    *MPLUS_JOBS,
]


async def _set_checkbox_by_name(page: Page, name: str, checked: bool) -> None:
    """Raidbots renders checkboxes as a visually-hidden (opacity: 0) native `<input>` next to a
    styled `<div>` standing in for it: Playwright's normal actionability check treats the
    invisible real input as unclickable, so `force=True` is needed to check/uncheck it directly.

    A no-op if the checkbox isn't present at all: Epic Profession Items has neither the
    off-spec nor catalyst checkbox (its "Items to Sim" panel is a completely different shape,
    just item-level tiles plus a preferred-stats dropdown), so callers that apply the same
    checkbox pass across every job type don't need to special-case that source themselves.
    """
    checkbox = page.locator(f'input[name="{name}"]')
    if await checkbox.count() == 0:
        return
    if checked:
        await checkbox.check(force=True)
    else:
        await checkbox.uncheck(force=True)


async def _select_highest_upgrade_track(page: Page) -> None:
    """ "Upgrade up to" is a react-select combobox, not a native <select>: its options only
    exist in the DOM once opened, and its instance id (`react-select-<N>-input`) shifts depending
    on how many other react-select widgets (region/realm pickers, etc.) rendered before it on the
    page, so `<N>` is read off the live combobox rather than hardcoded.

    Raidbots lists this dropdown's real upgrade tracks highest-to-lowest, with "Base level, no
    upgrades" always first: so the option right after that (index 1) is always the highest
    track currently offered, without needing to know its exact label (which shifts every season).
    """
    label = page.get_by_text("Upgrade up to", exact=False)
    combobox = label.locator("xpath=following-sibling::div[1]//*[@role='combobox']")
    combobox_id = await combobox.get_attribute("id")
    if combobox_id is None:
        raise SimFailedError("Could not find the 'Upgrade up to' dropdown.")
    option_prefix = combobox_id.removesuffix("-input")
    highest_option = page.locator(f'[id^="{option_prefix}-option-"]').nth(1)

    # force=True, NOT the JS-dispatched click _click_tile uses elsewhere: confirmed real that a
    # JS-dispatched .click() never opens this react-select combobox at all: it needs a genuine
    # mouse event, not just a DOM click. force=True dispatches that mouse event at the element's
    # literal on-screen coordinates without Playwright's usual "is anything covering this point"
    # check: which is exactly the failure mode _click_tile's docstring documents for Raidbots'
    # sticky "Run Droptimizer" bar: if it happens to overlap the combobox at the current scroll
    # position, the click silently lands on the bar instead, and the dropdown never opens.
    #
    # A scroll-to-center-then-click-force variant of this was tried and made things measurably
    # worse (100% failure on a live run, vs. this plain retry's much lower baseline flake rate) --
    # left unexplained (no live access to confirm why; leading theory is Raidbots setting CSS
    # `scroll-behavior: smooth`, which scrollIntoView() doesn't wait out, so the click fires
    # mid-animation at a stale coordinate): reverted rather than layering another unverified fix
    # on top. Just retries the plain click instead: confirmed real that the click occasionally
    # doesn't register at all, leaving no options in the DOM and the wait below timing out. Each
    # attempt gets half the original timeout so a genuine miss still fails within roughly the
    # original budget rather than doubling it.
    for attempt in range(2):
        await combobox.click(force=True)
        try:
            await highest_option.wait_for(
                state="visible", timeout=PAGE_LOAD_TIMEOUT_MS // 2
            )
            break
        except PlaywrightTimeoutError:
            if attempt == 1:
                raise
    await highest_option.click(force=True)


async def _select_preferred_stats(page: Page, preferred_stats: str) -> None:
    """Sets the "Preferred Stats" react-select combobox shown on the Epic Profession Items
    panel (crafted gear's selectable secondary stats) to one of PREFERRED_STATS_OPTIONS.

    Its own `role=combobox` `<input>` is an invisible a11y "dummy input" positioned off-screen by
    react-select: clicking it directly raises Playwright's "outside of viewport" error, unlike
    the input `_select_highest_upgrade_track` clicks for "Upgrade up to" (that one is on-screen).
    The visible control div next to the "Preferred Stats:" label is what needs the real click
    instead: confirmed live the same way as everywhere else in this module: a JS-dispatched
    click never opens the menu, only a genuine mouse event does.
    """
    control = page.locator(
        "xpath=//p[contains(text(), 'Preferred Stats')]/following-sibling::div"
        "//div[contains(@class, '-control')]"
    )
    if await control.count() == 0:
        raise SimFailedError("Could not find the 'Preferred Stats' dropdown.")
    await control.first.click(force=True)
    option = page.get_by_text(preferred_stats, exact=True)
    try:
        await option.wait_for(state="visible", timeout=PAGE_LOAD_TIMEOUT_MS // 2)
    except PlaywrightTimeoutError as exc:
        raise SimFailedError(
            f"'Preferred Stats' option {preferred_stats!r} never appeared."
        ) from exc
    await option.click(force=True)


async def _verify_sim_defaults(page: Page) -> None:
    """Applies to every job type (raid, profession, dungeon): Fight Style/Number of
    Bosses/Fight Length are a page-wide setting independent of which source is selected.
    """
    summary = page.get_by_text(EXPECTED_SIM_SUMMARY, exact=False)
    if await summary.count() == 0:
        raise SimFailedError(
            "Raidbots' default Simulation Options no longer read "
            f"'{EXPECTED_SIM_SUMMARY}': bot/raidbots_automation.py needs updating."
        )


async def _configure_default_upgrade_options(page: Page) -> None:
    """The default "drop upgrade track" flow (raid Mythic, or a plain Mythic+ dungeon level,
    i.e. DroptimizerJob.level_label is None): upgrades every equipped item to the highest
    track and includes catalyst conversions, per the user-specified defaults.
    """
    await _select_highest_upgrade_track(page)
    await _set_checkbox_by_name(page, "upgradeEquipped", True)
    await _set_checkbox_by_name(page, "offSpecItems", False)
    await _set_checkbox_by_name(
        page, "includeConversions", True
    )  # "Include Catalyst Items"


async def _configure_fixed_level_options(page: Page) -> None:
    """Voidforged/Great Vault tiles (and Epic Profession Items' item-level tiles) fix the item
    level outright, so there's no "Upgrade up to" dropdown to set: only the off-spec/catalyst
    checkboxes remain (a no-op via _set_checkbox_by_name for Epic Profession Items, which has
    neither).
    """
    await _set_checkbox_by_name(page, "offSpecItems", False)
    await _set_checkbox_by_name(
        page, "includeConversions", True
    )  # "Include Catalyst Items"


async def is_report_ready(report_id: str) -> bool:
    """A single, non-blocking check of whether `report_id`'s data.json (the same URL
    bot/raidbots_client.py:fetch_droptimizer_report reads) is actually populated yet.

    Raidbots redirects the browser to /simbot/report/<id> as soon as a run is queued, so it can
    show live progress on that page: confirmed real that data.json is still a 404 at that exact
    moment, well before the actual sim computation (several minutes, longer with High Precision)
    finishes writing it. Checking this endpoint directly is simpler and more robust than trying
    to detect completion from Raidbots' own in-page progress UI, which isn't something this
    module otherwise needs to understand. Exposed as a standalone check (rather than only a
    blocking wait) so scripts/run_raidbots_sims.py can poll many pending reports from one loop
    instead of dedicating a wait per report.
    """
    url = f"https://www.raidbots.com/reports/{report_id}/data.json"
    async with httpx.AsyncClient() as client:
        try:
            resp = await client.get(url, timeout=10)
        except httpx.HTTPError:
            return False
    # A real report's data.json is tens/hundreds of KB: a short response here is Raidbots'
    # placeholder/error body, not real report data.
    return resp.status_code == 200 and len(resp.content) > 1000


async def _click_tile(locator: Locator) -> None:
    """Waits for a source/dungeon/level tile to be visible, then dispatches a real DOM `.click()`
    on it via JS (`Locator.evaluate`) instead of a coordinate-based Playwright click.

    Confirmed real (by inspecting `document.elementFromPoint()` at the tile's own bounding-box
    center) that Raidbots' sticky bottom bar (`.submit-sticky-bar`, holding "Run Droptimizer" and
    "High Precision") can end up overlapping a tile once it's scrolled near the bottom of the
    viewport: observed specifically on the "Mythic+ Dungeons" tile (the first tile of the
    second source-tile row) after configuring a Profession-source job right before it. A
    coordinate click there (even with `force=True`, which skips Playwright's own interception
    check but still dispatches at that literal point) silently lands on the sticky bar instead of
    the tile: no exception, no network request, no state change: and since every later job in
    the same run reuses this same page and reloads to the same obstructed layout, one such click
    landing on the bar wedges every job after it, not just this one. Dispatching the click via
    the DOM API directly sidesteps hit-testing/coordinates entirely, so an overlapping element
    can't intercept it.
    """
    await locator.wait_for(state="visible", timeout=PAGE_LOAD_TIMEOUT_MS)
    await locator.evaluate("el => el.click()")


async def _select_source_and_configure(
    page: Page, job: DroptimizerJob, preferred_stats: str | None = None
) -> None:
    """Clicks the source (and dungeon/level) tile(s) for `job` and sets its upgrade options.
    Called by submit_paste_job once a pasted profile (real raider or spec-reference) has loaded.

    `preferred_stats`, if given, is only applied for a PROFESSION_SOURCE_LABEL job: that's the
    only source whose "Items to Sim" panel has a "Preferred Stats" dropdown at all (see
    _select_preferred_stats). Ignored for every other job type, same as consumable_preset being
    a no-op when unset.

    `.first` on the level tile specifically: a bare item-level number like "331" is short
    enough that it also appears throughout the "Items to Sim" candidate list once a source has
    ever been configured on this page/context before (each candidate item's own item-level badge
    reads the same "331"), confirmed real to throw a strict-mode "resolved to N elements" error
    rather than a timeout. The real level tile always renders above that candidate list in DOM
    order, so `.first` reliably picks it over any leftover candidate badge.

    `exact=True` on the source tile specifically: confirmed real that when a prior job on the
    same page/context found a spec had no loot from a given source, Raidbots leaves a
    "This spec has no loot from Mythic+ Dungeons: <dungeon>" message on screen, which survives
    into the next job's page (same restore-from-storage behavior noted on submit_paste_job
    below). A substring match (exact=False) against MPLUS_SOURCE_LABEL then resolves to both the
    real "Mythic+ Dungeons" tile and that leftover message (which contains the same phrase), a
    strict-mode violation that wedges every later job for that raider/profile in the run, not
    just this one. `exact=True` only matches an element whose full text equals the label, which
    the leftover message never does, so the real tile resolves cleanly regardless of what's left
    over from a previous job. Also applied to `tile_label` for the same reason. Not applied to the
    dungeon/level tiles: no equivalent collision has been observed for a dungeon name, and the
    level tile can't use it anyway (its "331" collision above is against an equally exact
    duplicate, not a superstring, which is why it needs `.first` instead).
    """
    try:
        await _click_tile(page.get_by_text(job.source_label, exact=True))
        if job.dungeon_label:
            await _click_tile(page.get_by_text(job.dungeon_label, exact=False))
        if job.tile_label:
            # `.first`, same reasoning as the level tile below: confirmed real (Heroic raid job,
            # run right after the Mythic job on the same page/context) that Raidbots' page can
            # carry a second exact-text "Heroic" element alongside the real tile once a prior
            # job has already rendered on this page -- a strict-mode "resolved to 2 elements"
            # error, not a timeout. The real tile still renders first in DOM order.
            await _click_tile(page.get_by_text(job.tile_label, exact=True).first)
        await _verify_sim_defaults(page)
        if job.level_label:
            await _click_tile(page.get_by_text(job.level_label, exact=False).first)
            await _configure_fixed_level_options(page)
            if job.source_label == PROFESSION_SOURCE_LABEL and preferred_stats:
                await _select_preferred_stats(page, preferred_stats)
        else:
            # Covers both the plain default flow (no tiles beyond source) and a tile_label job
            # (RAID_MYTHIC_JOB/RAID_HEROIC_JOB/every MPLUS_JOBS entry): confirmed real for Season 2
            # that picking a Raid Difficulty or Great Vault tile still reaches the normal
            # "Upgrade up to" dropdown afterward, unlike a level_label tile, which fixes the item
            # level outright.
            await page.get_by_text("Upgrade up to", exact=False).wait_for(
                state="visible", timeout=PAGE_LOAD_TIMEOUT_MS
            )
            await _configure_default_upgrade_options(page)
    except PlaywrightError as exc:
        # Catches PlaywrightTimeoutError (a subclass) too: a bare "331" level-tile match can also
        # raise a strict-mode "resolved to N elements" Error rather than timing out (see the
        # `.first` note above), which deserves the same "could not set sim options" wrapping
        # rather than falling through to the caller's generic "Unexpected error" handling.
        raise SimFailedError(f"Could not set sim options: {exc}") from exc


async def _click_run_and_wait_for_queue(
    page: Page, error_texts: dict[str, type[SimFailedError]]
) -> str:
    """Clicks 'Run Droptimizer' to actually submit the configured sim, then races the redirect
    to a queued report page against every text in `error_texts` (each mapped to the exception to
    raise if that text appears instead), returning the report id as soon as the run is queued --
    does NOT wait for the sim to actually finish computing (see is_report_ready).
    """
    try:
        await page.get_by_role("button", name="Run Droptimizer", exact=False).click(
            force=True
        )
    except PlaywrightTimeoutError as exc:
        raise SimFailedError(f"Could not click 'Run Droptimizer': {exc}") from exc

    # This only confirms the run was queued (Raidbots redirects here immediately, to show live
    # progress): it does NOT mean the sim has finished. See is_report_ready. Raced against
    # every known error banner rather than waiting out the full timeout for a run that already
    # failed instantly.
    url_wait = asyncio.ensure_future(
        page.wait_for_url(
            re.compile(r"/simbot/report/"), timeout=QUEUE_CONFIRM_TIMEOUT_MS
        )
    )
    error_waits = {
        text: asyncio.ensure_future(
            page.get_by_text(text, exact=False).wait_for(
                state="visible", timeout=QUEUE_CONFIRM_TIMEOUT_MS
            )
        )
        for text in error_texts
    }
    all_tasks = [url_wait, *error_waits.values()]
    try:
        done, _ = await asyncio.wait(all_tasks, return_when=asyncio.FIRST_COMPLETED)
        for text, task in error_waits.items():
            if task in done and task.exception() is None:
                raise error_texts[text](f"Raidbots reported: {text}")
        if url_wait not in done or url_wait.exception() is not None:
            raise SimFailedError("Run was never queued.")
    finally:
        for task in all_tasks:
            if not task.done():
                task.cancel()

    match = REPORT_ID_RE.search(page.url)
    if match is None:
        raise SimFailedError(f"Queued run URL had no report id: {page.url}")
    return match.group(1)


async def _apply_consumable_preset(
    page: Page, preset: DroptimizerConsumablePreset
) -> None:
    """Types this preset's flask/food/potion overrides into Raidbots' "Custom APL and SimC
    Options" box as plain SimC options (e.g. `flask=flask_of_...`): the same syntax Raidbots
    itself writes there when a value is picked from the Food/Flask/Potion dropdowns (confirmed
    real by inspecting the box's contents after picking a dropdown value), so typing the option
    lines directly is equivalent to using those dropdowns without needing to drive whatever
    widget type they turn out to be (a react-select combobox like "Upgrade up to" would need the
    same kind of force-click/retry workarounds documented above).

    `editor` is scoped to whichever `.cm-content` comes after the section's own header in
    document order (`xpath=following::...`), not an unqualified `.cm-content`: confirmed real
    that once a SimC Addon paste has already been submitted earlier in the same page/session,
    the "Custom APL and SimC Options" accordion starts collapsed and its own CodeMirror editor
    isn't even mounted until expanded, so an unqualified selector would silently re-target the
    *other* editor (the SimC Addon input itself) instead: no error, just a no-op that leaves
    "SimC Defaults" in place.

    Confirmed real via live report data (`rawFormData.apl` / `sim.players[0].flask`/`potion`),
    not just DOM inspection: a DOM-only readback of the editor's own text is NOT sufficient
    proof this landed. On the very first job of a fresh page (the accordion's initial
    collapsed-to-expanded transition, unlike a later job where browser-storage restore leaves it
    already expanded), the typed text can sit correctly in the DOM indefinitely -- readable back
    right after typing and still there seconds later -- while Raidbots' own submitted form
    state captures nothing at all, silently falling back to its own default flask/potion for the
    character's class/spec instead. `CUSTOM_APL_SETTLE_MS` waits on both sides of the edit (once
    the editor's visible/expanded, and once more after typing, before this function returns and
    the caller moves on to clicking "Run Droptimizer") close that race: 0/1 real submissions
    landed correctly without the waits, 3/3 landed correctly with them, in repeated testing
    against a real raider profile. `page.keyboard.type()` (real per-character key events) is
    used instead of `insert_text` (a CDP-level raw DOM/IME insertion, used elsewhere in this
    module for the SimC Addon paste) for the same reason: `insert_text` was confirmed to still
    fail even with the settle waits added. Every later job on the same page/session (where the
    accordion is already expanded from an earlier job) doesn't appear to need either the waits
    or real-keystroke typing, but there's no cheap way to tell that case apart from a fresh one
    here, and both are individually inexpensive next to a multi-minute sim, so they're applied
    unconditionally rather than only on a page's first-ever use of this box.
    """
    lines = [
        f"{option}={value.slug}"
        for option, value in (
            ("flask", preset.flask),
            ("food", preset.food),
            ("potion", preset.potion),
        )
        if value
    ]
    if not lines:
        return
    expected_text = "\n".join(lines)
    header = page.get_by_text("Custom APL and SimC Options", exact=False)
    editor = header.locator(
        "xpath=following::*[contains(concat(' ', normalize-space(@class), ' '), ' cm-content ')][1]"
    )
    if not await editor.is_visible():
        await header.first.click()
        await editor.wait_for(state="visible", timeout=PAGE_LOAD_TIMEOUT_MS // 2)
    await page.wait_for_timeout(CUSTOM_APL_SETTLE_MS)
    await editor.click(force=True)
    await page.keyboard.press("Control+A")
    await page.keyboard.type(expected_text, delay=20)
    await page.wait_for_timeout(CUSTOM_APL_SETTLE_MS)
    if await editor.inner_text() != expected_text:
        raise SimFailedError(
            "Could not apply the consumable preset: the Custom APL box doesn't reflect it."
        )


async def submit_paste_job(
    page: Page,
    label: str,
    raw_text: str,
    job: DroptimizerJob,
    consumable_preset: DroptimizerConsumablePreset | None = None,
    preferred_stats: str | None = None,
) -> str:
    """Configures and submits one Droptimizer run from a pasted SimC profile (`raw_text`) per
    `job`'s (source, dungeon, level) combination, returning its report id as soon as the run is
    queued: does NOT wait for the sim to actually finish computing (see is_report_ready).
    `raw_text` is built by scripts/run_raidbots_sims.py from RaiderCurrentGear/Raider.race/
    Raider.level via shared/simc_profile.py, needing no live Blizzard call at this point. `label`
    is used only in error messages.

    There's no "Loading character" step to wait out (no Blizzard lookup happens): the
    source-selection tiles _select_source_and_configure clicks next simply render a few seconds
    after the profile text is pasted, and Playwright's normal actionability waits on that first
    tile click are enough to cover it: confirmed real no separate "reveal" click of
    "Run Droptimizer" is needed (or wanted; see below) first.

    Raidbots' SimC input box is a CodeMirror editor, not a plain `<textarea>`, filled via
    `page.keyboard.insert_text` after focusing it, rather than `.fill()`, since CodeMirror
    doesn't reliably accept a value set the way a native form control does. It is NOT safe to
    assume `.cm-content` is unqualified-safe here (confirmed real: on a page reused across more
    than one job for the same raider, per the auto-restore behavior below, if an earlier job on
    this page already applied a consumable preset, the "Custom APL and SimC Options" editor
    comes back already expanded and mounted too, so an unqualified `.cm-content` hits Playwright's
    strict-mode violation with two matches). Scoped the same way `_apply_consumable_preset` scopes
    its own editor: whichever `.cm-content` comes after the "SIMC ADDON" button in document order.

    Confirmed real that Raidbots auto-restores the previously-submitted profile (and its
    already-chosen source/difficulty/upgrade-level) from browser storage on a fresh visit to
    BLANK_DROPTIMIZER_URL, rather than showing a genuinely blank form, whenever a page/context is
    reused across more than one submission (as scripts/run_raidbots_sims.py does): so `force`
    is needed on the editor click (the restored page's item-icon grid and hover tooltips
    otherwise intercept the click point until Playwright's actionability check times out), and
    the editor's existing content must be selected before inserting `raw_text`, or the new text
    would just land at the old cursor position inside the previous profile instead of replacing
    it. Both are no-ops on a genuinely first-time-empty editor, so this is safe either way. This
    auto-restore is also exactly why there's no "Run Droptimizer" reveal click here despite one
    existing in an earlier version of this function: confirmed real that when a previous job's
    full config was auto-restored, "Run Droptimizer" is already the *real* submit button the
    moment the page loads (not a tile-reveal step), so clicking it before re-selecting this job's
    own source/dungeon/level tiles silently resubmitted the *previous* job's leftover
    configuration under the newly-pasted text instead of this one's.

    `consumable_preset`/`preferred_stats`, if given, are already resolved by the caller against
    (wow_class, spec): unlike the old armory flow, there's no live page to scrape a spec chip
    off, since the caller already knows exactly which spec `raw_text` was built for.
    `consumable_preset` is applied last, after the source/dungeon/level tile clicks above, since
    those trigger a page re-render that would otherwise wipe out anything already typed into the
    Custom APL box; `preferred_stats` is applied by _select_source_and_configure itself, right
    after the same tile clicks that reveal its dropdown in the first place.
    """
    await page.goto(BLANK_DROPTIMIZER_URL, timeout=PAGE_LOAD_TIMEOUT_MS)

    try:
        simc_addon_button = page.get_by_role("button", name="SIMC ADDON", exact=False)
        await simc_addon_button.click()
        editor = simc_addon_button.locator(
            "xpath=following::*[contains(concat(' ', normalize-space(@class), ' '), "
            "' cm-content ')][1]"
        )
        await editor.click(force=True)
        await page.keyboard.press("Control+A")
        await page.keyboard.insert_text(raw_text)
    except PlaywrightTimeoutError as exc:
        raise SimFailedError(f"Profile {label!r} never loaded on Raidbots.") from exc

    await _select_source_and_configure(page, job, preferred_stats)

    if consumable_preset is not None:
        await _apply_consumable_preset(page, consumable_preset)

    return await _click_run_and_wait_for_queue(
        page,
        {
            RAIDBOTS_WEIRD_ERROR_TEXT: NoDroptimizerCandidatesError,
            SIMC_REJECTED_TEXT: SimcProfileRejectedError,
        },
    )


async def run_droptimizer_sim(
    page: Page,
    label: str,
    raw_text: str,
    job: DroptimizerJob = RAID_MYTHIC_JOB,
    consumable_preset: DroptimizerConsumablePreset | None = None,
    preferred_stats: str | None = None,
) -> str:
    """Submits one Droptimizer run per `job` and blocks until it's actually finished, returning
    the report id. Convenience wrapper around submit_paste_job + is_report_ready for one-off/
    manual testing (e.g. spot-checking a job after a Raidbots UI change, per the module
    docstring): scripts/run_raidbots_sims.py uses the two separately instead, so it can submit
    many raiders/profiles without blocking on each one in turn.
    """
    report_id = await submit_paste_job(
        page, label, raw_text, job, consumable_preset, preferred_stats
    )
    deadline = asyncio.get_running_loop().time() + RUN_TIMEOUT_MS / 1000
    while asyncio.get_running_loop().time() < deadline:
        if await is_report_ready(report_id):
            return report_id
        await asyncio.sleep(REPORT_POLL_INTERVAL_SECONDS)
    raise SimFailedError(
        f"Report {report_id} never became available within {RUN_TIMEOUT_MS // 1000}s."
    )
