"""Drives Raidbots' Droptimizer web UI with a headless browser (Playwright) to start a Droptimizer
run, since Raidbots has no API to submit one (see bot/raidbots_client.py) -- only officers
clicking "Run Droptimizer" on raidbots.com can start a real one.

Experimental: this module has no DB access and is the only place that talks to Raidbots' UI, so
it (plus scripts/run_raidbots_sims.py, which calls it) can be deleted outright if this turns out
unreliable or against Raidbots' terms of service, with nothing elsewhere depending on it.

Raidbots' Droptimizer form is a React app with no server-rendered `<option>`/`<select>`
elements for "Upgrade up to" (it's a react-select combobox) and no `<label for>` association
(labels wrap their input directly instead) -- selectors below were derived by loading the live
form and inspecting its rendered DOM/network responses (real `<input name="...">` attributes,
not CSS classes, since Raidbots' own class names are hashed/unstable across their deploys), not
guessed from the visible UI alone. Still worth a spot check against a single raider
(run_droptimizer_sim against one Raider) after any Raidbots UI change before trusting a full run.

Confirmed live: Fight Style ("Patchwerk"), Number of Bosses ("1 Boss"), and Fight Length
("5 minutes") already match what we want as Raidbots' own defaults, so this module never touches
them -- `_verify_sim_defaults` just sanity-checks that summary text still reads that way, so a
future Raidbots default change fails loudly instead of silently simming under the wrong settings.
Likewise "Include Catalyst Items" defaults on and "Include Off-Spec Items" defaults off already;
only "Upgrade up to" and "Upgrade All Equipped Gear to the Same Level" need to be set.

Confirmed real (by submitting two runs ~7s apart and watching both report pages progress
independently at once, each "running at 1x power (32 dedicated CPU cores)") that Raidbots does
NOT restrict a non-premium account to one run at a time -- submitting a second run while a first
is still processing is accepted and runs genuinely in parallel, not queued behind it. So
scripts/run_raidbots_sims.py submits runs in capped batches (MAX_CONCURRENT_SUBMISSIONS) with a
short stagger between each submission, rather than fully waiting out one raider's run before
starting the next -- the cap exists as a courtesy limit on a free community tool, not because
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
from shared.models import Raider
from web.config import settings

log = logging.getLogger(__name__)

# Raidbots' source tile label for the current season's raid instances (see the "Choose a
# source" tile grid on the Droptimizer form) -- update when a new raid tier releases and gets
# its own tile.
RAID_SOURCE_LABEL = "Season 1 Raids"
PROFESSION_SOURCE_LABEL = "Epic Profession Items"
MPLUS_SOURCE_LABEL = "Mythic+ Dungeons"

# The 8 current-season Mythic+ dungeon tile labels (see the "Dungeons" tile grid shown once
# "Mythic+ Dungeons" is selected as the source) -- Raidbots' own "All Dungeons" combined option
# requires Raidbots Premium (confirmed real: labeled "Requires Raidbots Premium" on the tile
# itself), so each dungeon has to be simmed individually instead of in one combined run. Update
# this list when the Mythic+ rotation changes.
MPLUS_DUNGEONS = [
    "Algeth'ar Academy",
    "Magisters' Terrace",
    "Maisara Caverns",
    "Nexus-Point Xenas",
    "Pit of Saron",
    "Seat of the Triumvirate",
    "Skyreach",
    "Windrunner Spire",
]

# Sanity-checked (not set) against Raidbots' own "Simulation Options" summary text, which
# already defaults to exactly this -- see the module docstring.
EXPECTED_SIM_SUMMARY = "Patchwerk, 1 Boss, 5 minutes"

# Droptimizer run + queue time on Raidbots can run several minutes; this is a ceiling, not an
# expected time.
RUN_TIMEOUT_MS = 15 * 60 * 1000
PAGE_LOAD_TIMEOUT_MS = 30 * 1000
REPORT_POLL_INTERVAL_SECONDS = 60

# Separate, more generous timeout for the post-click redirect to the queued report page --
# confirmed real that this step alone (not character load or form config, both consistently
# fast) starts occasionally missing PAGE_LOAD_TIMEOUT_MS once many other sims are already
# queued/running (e.g. late in a large batch submission), presumably because Raidbots' own
# server is busier at that point, not because anything on our end is slower.
QUEUE_CONFIRM_TIMEOUT_MS = 90 * 1000

# Confirmed real: Raidbots shows this instead of queuing a run when a source/dungeon selection
# has too few eligible items to build a sim (observed on a dungeon whose "Items to Sim" list had
# only a single already-equipped-or-better weapon for a given class/spec) -- an instant, genuine
# failure, not a timing issue, so it's raced against the normal queue-confirm redirect below
# rather than left to time out.
RAIDBOTS_WEIRD_ERROR_TEXT = (
    "Something weird happened, try clearing and re-entering your SimC input"
)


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


BLANK_DROPTIMIZER_URL = "https://www.raidbots.com/simbot/droptimizer"

# Shown (in place of the source-selection tiles) when Raidbots actually simulates a pasted SimC
# profile and finds something wrong with it -- confirmed real on a SimulationCraft default
# profile referencing a talent-gated buff no longer valid for its build this season. Distinct
# from RAIDBOTS_WEIRD_ERROR_TEXT (no upgrade candidates for an otherwise-valid character), and
# only reachable via the pasted-SimC-text flow (submit_job's real-character flow never hits it,
# since Raidbots' own armory lookup can't produce an invalid actor).
SIMC_REJECTED_TEXT = "SimulationCraft rejected this input"


def _droptimizer_url(raider: Raider) -> str:
    """Same deep link as web/routers/raid.py:_raidbots_droptimizer_url, duplicated rather than
    imported so this module has no dependency on the web package (keeps it removable on its
    own -- see the module docstring).
    """
    return (
        "https://www.raidbots.com/simbot/droptimizer"
        f"?region={settings.bnet_region}&realm={raider.realm_slug}&name={raider.character_name}"
    )


@dataclass(frozen=True)
class DroptimizerJob:
    """One (source, dungeon, level) combination to sim. `key` is a short human-readable id used
    only for our own logging/results, not anything Raidbots itself understands.

    `level_label` is None for the default "drop upgrade track" flow (raid Mythic, or a plain
    Mythic+ dungeon level) -- selecting a Voidforged or Great Vault tile instead fixes the item
    level outright and removes the "Upgrade up to" dropdown from the DOM entirely (confirmed
    real), so those jobs set `level_label` to that tile's own text instead.
    """

    key: str
    source_label: str
    dungeon_label: str | None = None
    level_label: str | None = None


RAID_MYTHIC_JOB = DroptimizerJob(key="raid-mythic", source_label=RAID_SOURCE_LABEL)
RAID_VOIDFORGED_JOB = DroptimizerJob(
    key="raid-voidforged-myth",
    source_label=RAID_SOURCE_LABEL,
    level_label="Voidforged (Myth)",
)
PROFESSION_JOBS = [
    DroptimizerJob(
        key=f"profession-{level}",
        source_label=PROFESSION_SOURCE_LABEL,
        level_label=level,
    )
    for level in ("285", "295")
]
MPLUS_JOBS = [
    DroptimizerJob(
        key=f"dungeon-{dungeon}-{suffix}",
        source_label=MPLUS_SOURCE_LABEL,
        dungeon_label=dungeon,
        level_label=level_label,
    )
    for dungeon in MPLUS_DUNGEONS
    for suffix, level_label in (
        ("vault10", "+10 Vault"),
        ("voidforged-myth", "Voidforged (Myth)"),
    )
]
ALL_JOBS = [RAID_MYTHIC_JOB, RAID_VOIDFORGED_JOB, *PROFESSION_JOBS, *MPLUS_JOBS]


async def _set_checkbox_by_name(page: Page, name: str, checked: bool) -> None:
    """Raidbots renders checkboxes as a visually-hidden (opacity: 0) native `<input>` next to a
    styled `<div>` standing in for it -- Playwright's normal actionability check treats the
    invisible real input as unclickable, so `force=True` is needed to check/uncheck it directly.

    A no-op if the checkbox isn't present at all -- Epic Profession Items has neither the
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
    """ "Upgrade up to" is a react-select combobox, not a native <select> -- its options only
    exist in the DOM once opened, and its instance id (`react-select-<N>-input`) shifts depending
    on how many other react-select widgets (region/realm pickers, etc.) rendered before it on the
    page, so `<N>` is read off the live combobox rather than hardcoded.

    Raidbots lists this dropdown's real upgrade tracks highest-to-lowest, with "Base level, no
    upgrades" always first -- so the option right after that (index 1) is always the highest
    track currently offered, without needing to know its exact label (which shifts every season).
    """
    label = page.get_by_text("Upgrade up to", exact=False)
    combobox = label.locator("xpath=following-sibling::div[1]//*[@role='combobox']")
    combobox_id = await combobox.get_attribute("id")
    if combobox_id is None:
        raise SimFailedError("Could not find the 'Upgrade up to' dropdown.")
    option_prefix = combobox_id.removesuffix("-input")

    # force=True, NOT the JS-dispatched click _click_tile uses elsewhere: confirmed real that a
    # JS-dispatched .click() never opens this react-select combobox at all -- it needs a genuine
    # mouse event, not just a DOM click. So this keeps the coordinate-based force=True click
    # despite carrying the same sticky "Run Droptimizer" bar risk described on _click_tile
    # (confirmed real the bar can overlap this control for some characters/scroll positions) --
    # no failure has actually been observed here (unlike the tile clicks _click_tile fixes), and
    # switching it over trades a real fix for an introduced regression.
    await combobox.click(force=True)
    highest_option = page.locator(f'[id^="{option_prefix}-option-"]').nth(1)
    await highest_option.wait_for(state="visible", timeout=PAGE_LOAD_TIMEOUT_MS)
    await highest_option.click(force=True)


async def _verify_sim_defaults(page: Page) -> None:
    """Applies to every job type (raid, profession, dungeon) -- Fight Style/Number of
    Bosses/Fight Length are a page-wide setting independent of which source is selected.
    """
    summary = page.get_by_text(EXPECTED_SIM_SUMMARY, exact=False)
    if await summary.count() == 0:
        raise SimFailedError(
            "Raidbots' default Simulation Options no longer read "
            f"'{EXPECTED_SIM_SUMMARY}' -- bot/raidbots_automation.py needs updating."
        )


async def _configure_default_upgrade_options(page: Page) -> None:
    """The default "drop upgrade track" flow (raid Mythic, or a plain Mythic+ dungeon level,
    i.e. DroptimizerJob.level_label is None) -- upgrades every equipped item to the highest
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
    level outright, so there's no "Upgrade up to" dropdown to set -- only the off-spec/catalyst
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
    show live progress on that page -- confirmed real that data.json is still a 404 at that exact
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
    # A real report's data.json is tens/hundreds of KB -- a short response here is Raidbots'
    # placeholder/error body, not real report data.
    return resp.status_code == 200 and len(resp.content) > 1000


async def _click_tile(locator: Locator) -> None:
    """Waits for a source/dungeon/level tile to be visible, then dispatches a real DOM `.click()`
    on it via JS (`Locator.evaluate`) instead of a coordinate-based Playwright click.

    Confirmed real (by inspecting `document.elementFromPoint()` at the tile's own bounding-box
    center) that Raidbots' sticky bottom bar (`.submit-sticky-bar`, holding "Run Droptimizer" and
    "High Precision") can end up overlapping a tile once it's scrolled near the bottom of the
    viewport -- observed specifically on the "Mythic+ Dungeons" tile (the first tile of the
    second source-tile row) after configuring a Profession-source job right before it. A
    coordinate click there (even with `force=True`, which skips Playwright's own interception
    check but still dispatches at that literal point) silently lands on the sticky bar instead of
    the tile: no exception, no network request, no state change -- and since every later job in
    the same run reuses this same page and reloads to the same obstructed layout, one such click
    landing on the bar wedges every job after it, not just this one. Dispatching the click via
    the DOM API directly sidesteps hit-testing/coordinates entirely, so an overlapping element
    can't intercept it.
    """
    await locator.wait_for(state="visible", timeout=PAGE_LOAD_TIMEOUT_MS)
    await locator.evaluate("el => el.click()")


async def _select_source_and_configure(page: Page, job: DroptimizerJob) -> None:
    """Clicks the source (and dungeon/level) tile(s) for `job` and sets its upgrade options.
    Shared by submit_job (real character, looked up via Raidbots' armory integration) and
    submit_spec_profile_job (a pasted SimC profile, no real character) -- once a character or
    profile is loaded, Raidbots' source-selection UI is identical either way.

    `.first` on the level tile specifically -- a bare item-level number like "295" is short
    enough that it also appears throughout the "Items to Sim" candidate list once a source has
    ever been configured on this page/context before (each candidate item's own item-level badge
    reads the same "295"/"285"/etc.), confirmed real to throw a strict-mode "resolved to N
    elements" error rather than a timeout. The real level tile always renders above that
    candidate list in DOM order, so `.first` reliably picks it over any leftover candidate badge.
    """
    try:
        await _click_tile(page.get_by_text(job.source_label, exact=False))
        if job.dungeon_label:
            await _click_tile(page.get_by_text(job.dungeon_label, exact=False))
        await _verify_sim_defaults(page)
        if job.level_label:
            await _click_tile(page.get_by_text(job.level_label, exact=False).first)
            await _configure_fixed_level_options(page)
        else:
            await page.get_by_text("Upgrade up to", exact=False).wait_for(
                state="visible", timeout=PAGE_LOAD_TIMEOUT_MS
            )
            await _configure_default_upgrade_options(page)
    except PlaywrightError as exc:
        # Catches PlaywrightTimeoutError (a subclass) too -- a bare "295"/"285" level-tile match
        # can also raise a strict-mode "resolved to N elements" Error rather than timing out (see
        # the `.first` note above), which deserves the same "could not set sim options" wrapping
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
    # progress) -- it does NOT mean the sim has finished. See is_report_ready. Raced against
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


async def submit_job(page: Page, raider: Raider, job: DroptimizerJob) -> str:
    """Configures and submits one Droptimizer run for `raider` per `job`'s (source, dungeon,
    level) combination, returning its report id as soon as the run is queued -- does NOT wait
    for the sim to actually finish computing (see is_report_ready). Since Raidbots runs multiple
    non-premium submissions in parallel rather than queuing them behind each other (see the
    module docstring), scripts/run_raidbots_sims.py calls this once per (raider, job) pair in
    quick succession rather than waiting out each one in turn.

    Raises SimFailedError if the character fails to load, or the source/dungeon/level tile or a
    form field can't be found/set.
    """
    await page.goto(_droptimizer_url(raider), timeout=PAGE_LOAD_TIMEOUT_MS)

    try:
        await page.get_by_text("Loading character", exact=False).wait_for(
            state="hidden", timeout=PAGE_LOAD_TIMEOUT_MS
        )
    except PlaywrightTimeoutError as exc:
        raise SimFailedError(
            f"Character never loaded on Raidbots ({raider.realm_slug})."
        ) from exc

    await _select_source_and_configure(page, job)
    return await _click_run_and_wait_for_queue(
        page, {RAIDBOTS_WEIRD_ERROR_TEXT: NoDroptimizerCandidatesError}
    )


async def submit_spec_profile_job(
    page: Page, profile_label: str, raw_text: str, job: DroptimizerJob
) -> str:
    """Same as submit_job, but for a SimcDefaultProfile's raw_text pasted into Raidbots' "SimC
    Addon" input tab instead of a real roster character looked up by name/realm -- for running a
    genuine spec-reference Droptimizer sim with no real character needed (see
    SimcDefaultProfile's docstring). `profile_label` is used only in error messages, so this
    module still takes no DB-model dependency beyond the plain str/Raider types it already needs.

    Unlike the armory flow, there's no "Loading character" step to wait out (no Blizzard lookup
    happens): the source-selection tiles _select_source_and_configure clicks next simply render
    a few seconds after the profile text is pasted, and Playwright's normal actionability waits
    on that first tile click are enough to cover it -- confirmed real no separate "reveal" click
    of "Run Droptimizer" is needed (or wanted; see below) first.

    Raidbots' SimC input box is a CodeMirror editor, not a plain `<textarea>` -- located via its
    `.cm-content` class (confirmed the only contenteditable element on the page) and filled via
    `page.keyboard.insert_text` after focusing it, rather than `.fill()`, since CodeMirror doesn't
    reliably accept a value set the way a native form control does.

    Confirmed real that Raidbots auto-restores the previously-submitted profile (and its
    already-chosen source/difficulty/upgrade-level) from browser storage on a fresh visit to
    BLANK_DROPTIMIZER_URL, rather than showing a genuinely blank form, whenever a page/context is
    reused across more than one submission (as scripts/run_raidbots_sims.py does) -- so `force`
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
    """
    await page.goto(BLANK_DROPTIMIZER_URL, timeout=PAGE_LOAD_TIMEOUT_MS)

    try:
        await page.get_by_role("button", name="SIMC ADDON", exact=False).click()
        await page.locator(".cm-content").click(force=True)
        await page.keyboard.press("Control+A")
        await page.keyboard.insert_text(raw_text)
    except PlaywrightTimeoutError as exc:
        raise SimFailedError(
            f"Profile {profile_label!r} never loaded on Raidbots."
        ) from exc

    await _select_source_and_configure(page, job)
    return await _click_run_and_wait_for_queue(
        page,
        {
            RAIDBOTS_WEIRD_ERROR_TEXT: NoDroptimizerCandidatesError,
            SIMC_REJECTED_TEXT: SimcProfileRejectedError,
        },
    )


async def submit_droptimizer_sim(page: Page, raider: Raider) -> str:
    """Backwards-compatible alias for the default raid-Mythic job -- scripts/run_raidbots_sims.py's
    main all-raiders flow calls this directly.
    """
    return await submit_job(page, raider, RAID_MYTHIC_JOB)


async def run_droptimizer_sim(
    page: Page, raider: Raider, job: DroptimizerJob = RAID_MYTHIC_JOB
) -> str:
    """Submits one Droptimizer run for `raider` per `job` and blocks until it's actually
    finished, returning the report id. Convenience wrapper around submit_job + is_report_ready
    for one-off/manual testing (e.g. spot-checking a single raider/job after a Raidbots UI
    change, per the module docstring) -- scripts/run_raidbots_sims.py uses the two separately
    instead, so it can submit many raiders without blocking on each one in turn.
    """
    report_id = await submit_job(page, raider, job)
    deadline = asyncio.get_running_loop().time() + RUN_TIMEOUT_MS / 1000
    while asyncio.get_running_loop().time() < deadline:
        if await is_report_ready(report_id):
            return report_id
        await asyncio.sleep(REPORT_POLL_INTERVAL_SECONDS)
    raise SimFailedError(
        f"Report {report_id} never became available within {RUN_TIMEOUT_MS // 1000}s."
    )
