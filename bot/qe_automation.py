"""Drives questionablyepic.com/live ("QE Live") with a headless browser (Playwright) to run its
healer-focused Upgrade Finder, since computing a *new* result requires a real browser session
clicking through QE Live's UI: there is no submit-a-sim API. Reading back an *existing* result
is a different story: every completed run gets a real, persisted, publicly-readable report at
`questionablyepic.com/live/upgradereport/<id>` (confirmed live), backed by a genuine JSON API
(`getUpgradeReport.php?reportID=<id>`, see fetch_qe_report_summary): much closer to Raidbots'
data.json than the "no API at all" framing above suggests, just undocumented.

Purely paste-driven, same idiom as bot/raidbots_automation.py: every submission pastes an
already-built SimC profile string for a real roster raider (scripts/run_qe_upgrade_finder.py
builds it from RaiderCurrentGear/Raider.race/Raider.level, shared/simc_profile.py) into QE's
"Import Gear" form. QE Live is healer-only (see HEALER_SPEC_TILES) and has no talent system of
its own (it uses a "Playstyle" dropdown that already defaults to a sensible per-spec value), so
unlike Raidbots this module never needs a talent string or a SimcTalentPreset lookup.

Two ingestion paths share this module: the automated flow (scripts/run_qe_upgrade_finder.py)
drives a full onboard/import/configure/submit sequence and reads the result straight off the live
page; the manual-paste flow (web/routers/raid.py:_ingest_qe_report, wired into the same "Add a
sim" form Droptimizer report URLs use) instead takes an officer-pasted report URL, resolves
character/spec via the plain HTTP JSON API above, then still needs a real browser
(scrape_report_by_id) to read slot/source/tier data: confirmed live that reloading a report's
own URL fresh lands straight on the same populated "Upgrades By Slot" view a fresh submission
does, so no gear re-import is needed, just a page load.

Experimental: this module has no DB access and is the only place that talks to QE Live's UI, so
it (plus scripts/run_qe_upgrade_finder.py, which calls it, and web/routers/raid.py's
_ingest_qe_report/_upsert_qe_sim, which call it for the manual-paste path) can be deleted outright
if this turns out unreliable, with nothing elsewhere depending on it.

QE Live is a React (MUI) app with no server-rendered `<option>`/native controls for its sliders
or dropdowns: selectors below were derived by loading the live site with a headless browser and
inspecting its rendered DOM/network traffic (real MUI class names, `input[type="range"]`
min/max/value attributes, the outgoing `addUpgradeReport.php` POST body), not guessed from the
visible UI alone:

- Every label/button lookup in this module uses the plain substring `text=` locator engine
  (`page.locator(f"text={label}")`, case-insensitive substring match), never `get_by_text` with an
  exact/regex match: confirmed real that several of QE Live's real buttons ("Accept" on the
  consent modal, "Import Gear" in the top nav) don't resolve to a single clean text node an exact
  match can hit (likely a nested icon/span or extra whitespace), so an exact match silently finds
  nothing and times out with no error, while the same label matches fine via substring. Costly to
  rediscover (each occurrence looked like the flow itself was flaky, when it was actually always
  this one thing), so this convention is deliberate and should stay consistent if this module is
  extended.
- The onboarding modal (era/class tile/"BEGIN!") is a genuine blocking MUI modal (its backdrop
  intercepts every click on the page behind it, confirmed by a Playwright click timing out with
  "subtree intercepts pointer events") that only appears once per fresh browser context: there
  is no login, so nothing persists it across contexts. Class tiles map 1:1 to a healer spec, not
  a class (see HEALER_SPEC_TILES).
- A separate cookie/ad-consent modal (also blocking) appears on first load of a fresh context, AND
  confirmed real to independently reappear again at multiple later points too (after "Begin!",
  before "Import Gear", before "Upgrade Finder", before "Go!": presumably an async CMP
  re-rendering on each SPA route change): a single dismiss right after page load is nowhere near
  enough. Every function in this module calls _dismiss_cookie_consent defensively immediately
  before its own first click, since a swallowed click lands silently on the modal's backdrop
  instead of the intended element with no exception raised, and this was confirmed to happen at
  every one of those points during manual testing, not just onboarding.
- The Crafted Gear item-level control is a real `<input type="range">` nested inside a MUI
  `Slider` component (not a plain native control): focusing it and pressing `End` was confirmed
  live to only move it one step (a site quirk fighting the native jump-to-max behavior), while
  repeated `ArrowRight` presses reliably drive it to true max and clamp safely there. It already
  defaults to max on its own, but is driven the same way defensively (see
  _drive_crafted_gear_slider_to_max).
- The Mythic+ Key Level control used to be a second `<input type="range">` (confirmed live via
  index-based `querySelectorAll` lookup, see git history) but QE Live replaced it at some point
  before 2026-08-17 with a `MuiToggleButtonGroup` of discrete tiles (M0/+2/3/+4/.../+10, no
  slider at all): confirmed live this broke the old index-based lookup outright (`slider_index=1`
  resolved to `undefined` once only one native range input remained on the page, raising
  `Cannot read properties of undefined (reading 'focus')` -- the exact failure every automated
  run hit until this was found and fixed). The highest tile is confirmed selected by default
  already, but _select_max_mythic_plus_key_level still clicks it defensively rather than trusting
  that default blindly, same rationale as the Crafted Gear slider above.
- Both controls above are now located by scoping to their own section heading (`<h5>` text
  "Mythic+ Key Level"/"Crafted Gear") via _find_element_after_heading, not a page-wide element
  index: the index-based approach is exactly what broke when QE Live's layout changed one control
  but not the other, and a heading-scoped lookup survives that kind of layout change since it
  doesn't depend on how many matching elements exist elsewhere on the page.
- The "Secondaries" dropdown (crafted gear's selectable secondary-stat pair) is a native MUI
  Select, not a react-select combobox like Raidbots' "Preferred Stats": its control is a
  `role="button"` div that opens a real `<li role="option">` listbox on click. Confirmed live (via
  a headless-browser spike) it only offers 6 unordered pairs of the 4 secondary stats
  ("Crit / Mastery", "Crit / Haste", "Crit / Versatility", "Haste / Mastery",
  "Haste / Versatility", "Mastery / Versatility"), unlike Raidbots' 12 *ordered* pairs -- see
  _QE_SECONDARIES_OPTIONS. Its default does NOT reliably match a good pair for every spec (unlike
  what was first assumed), so configure_upgrade_finder now overrides it from the same
  DroptimizerCraftedStatsPreset used by Raidbots automation, rather than leaving it untouched.
  _select_secondary_stats's opening click on this control is deliberately NOT `force=True`
  (unlike most clicks in this module): confirmed live (2026-08-17) that a forced click here no
  longer opens the listbox at all, while a plain, actionability-checked click does.
- QE Live's Import Gear modal gained a 3rd checkbox, "Auto Catalyze", at some point before
  2026-08-17: left untouched (neither checked nor unchecked) by import_gear, same as Playstyle
  above -- only "Upgrade ALL to Max Level"/"Upgrade Vault to Max Level" are still explicitly set.
- Both "Upgrade ALL to Max Level" and "Upgrade Vault to Max Level" checkboxes in the Import Gear
  modal must be checked before Submit: confirmed real that only "Upgrade Vault to Max Level" is
  checked by default, so a first pass that assumed both defaulted correctly under-configured every
  import (a real mistake caught during manual testing before this module was written).
- Clicking "GO!" fires `POST https://questionablyepic.com/api/addUpgradeReport.php` with the
  entire computed result as its JSON request body (QE's own telemetry/Hall-of-Fame upload),
  captured via a Playwright request listener registered before the click since it's an outgoing
  request rather than a fetchable response. This payload has no slot and no boss/dungeon
  attribution per item (just item id/dropLoc/dropDifficulty/percDiff), so as of the DOM-scraping
  rework below it's kept only best-effort for `timeCreated`/`ufSettings` context: the real
  result data comes from scrape_upgrades_by_slot instead (see its docstring).
- QE Live's "Upgrades By Slot" tab (confirmed live via a DOM spike, not derivable from the POST
  body above) renders every candidate item: not just genuine upgrades: grouped into 14 real
  equipment-slot accordions, each item card a real Wowhead link (`item=<id>`), a real Blizzard
  icon path, and a "Source: <boss/dungeon/profession name>" line, giving item_id/name/icon/
  item_level/perc_diff/source with zero Blizzard API calls needed. Confirmed this tab's own
  candidate list already spans every dropLoc (Raid/Dungeon/Crafted/Delves) at once, same as the
  POST body above, so scraping just this one tab (not also RAID/DUNGEON/CRAFTED/DELVES) is a
  complete result set.
"""

import asyncio
import json
import logging
import re

import httpx
from playwright.async_api import (
    Error as PlaywrightError,
    Locator,
    Page,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)

from bot.blizzard import fetch_item_tier

log = logging.getLogger(__name__)


QE_LIVE_URL = "https://questionablyepic.com/live/"

# A saved QE Live report's own shareable URL, confirmed live to exist (unlike the old assumption
# that QE Live had no persisted-report equivalent to Raidbots' data.json): reloading this URL
# fresh lands on the same fully-computed results view a live "Go!" submission does, with no gear
# re-import needed. `reportID` is an opaque alphanumeric slug, not a numeric id.
QE_REPORT_ID_RE = re.compile(r"upgradereport/([A-Za-z0-9]+)")

# Same desktop Chrome UA/viewport used by scripts/run_raidbots_sims.py's own browser automation --
# duplicated rather than imported (bot shouldn't depend on scripts/), same rationale as
# bot/raidbots_client.py's own duplicate of _TIER_ARMOR_SLOTS.
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
BROWSER_VIEWPORT = {"width": 1366, "height": 900}

# (wow_class, spec) -> the class tile's visible text on QE Live's onboarding screen. QE Live only
# ever shows these 7 tiles: it's a healer-only tool, so this dict doubles as both the tile
# lookup and the full healer-spec allowlist (its keys) that scripts/run_qe_upgrade_finder.py
# checks a raider's (wow_class, sim_spec) against.
HEALER_SPEC_TILES: dict[tuple[str, str], str] = {
    ("Paladin", "Holy"): "PALADIN",
    ("Druid", "Restoration"): "DRUID",
    ("Evoker", "Preservation"): "EVOKER",
    ("Priest", "Discipline"): "D PRIEST",
    ("Priest", "Holy"): "H PRIEST",
    ("Shaman", "Restoration"): "SHAMAN",
    ("Monk", "Mistweaver"): "MONK",
}

PAGE_LOAD_TIMEOUT_MS = 30 * 1000
# QE's "GO!" computes and uploads its result synchronously (no queued sim, unlike Raidbots) --
# confirmed live this resolves in a few seconds, so this is generous headroom, not an expected
# wait time.
RESULT_CAPTURE_TIMEOUT_MS = 30 * 1000

_UPGRADE_REPORT_URL_FRAGMENT = "addUpgradeReport.php"

# Number of ArrowRight presses to drive the Crafted Gear item-level slider to its own max --
# generous headroom since the input silently stops moving once it hits its own max regardless of
# how many extra presses are sent. Only used for that one slider now: the Mythic+ Key Level
# control is a MuiToggleButtonGroup, not a slider (see module docstring).
_SLIDER_MAX_ARROW_PRESSES = 13


class QeSimFailedError(Exception):
    """Raised when a QE Live Upgrade Finder run doesn't produce a result within
    RESULT_CAPTURE_TIMEOUT_MS, or the page doesn't behave as expected (a field couldn't be found/
    set)."""


class QeNonHealerSpecError(QeSimFailedError):
    """Raised by the caller (scripts/run_qe_upgrade_finder.py) when a raider's
    (Raider.wow_class, Raider.sim_spec) isn't one of the 7 healer specs QE Live supports (see
    HEALER_SPEC_TILES): checked before a profile is even built, so a non-healer raider's run
    never opens a browser page at all. A subclass of QeSimFailedError, treated as a benign skip
    the same way Raidbots' NonDpsSpecError is."""


class QeMissingSimSpecError(QeSimFailedError):
    """Raised by the caller when a raider has no Raider.sim_spec set: there's no way to know
    which QE Live class tile to pick without it. A subclass of QeSimFailedError, treated as a
    benign skip: the fix is an officer setting Sim Spec in /raid/'s Roster tab, not retrying."""


class QeGearUnchangedError(QeSimFailedError):
    """Raised by the caller when a raider's current gear exactly matches
    shared.models.QeGearSnapshot's recorded signature: the existing result already reflects
    what's equipped, so resubmitting would just reproduce it. Checked before a profile is even
    built, so an unchanged raider's run never opens a browser page at all. A subclass of
    QeSimFailedError, treated as a benign skip the same way Raidbots' GearUnchangedError is."""


class QeReportNotFoundError(Exception):
    """Raised when a pasted QE Live report id doesn't resolve to a real report
    (getUpgradeReport.php returns no usable data): mirrors
    bot/raidbots_client.py:ReportNotFoundError for the manual paste flow on /raid/'s BIS tab.
    Unlike Raidbots, QE Live's own reports have no confirmed retention window, so this is treated
    as "not found" rather than "expired."
    """


async def _dismiss_cookie_consent(page: Page) -> None:
    """QE Live shows a blocking ad/cookie-consent modal (its backdrop intercepts clicks on
    everything behind it, same as the onboarding modal) that can appear more than once in a
    single browser context: confirmed real that a fresh context's first load *and* the
    navigation right after clicking "Begin!" can each independently trigger the consent tool to
    (re-)render, presumably an async CMP re-initializing on the SPA route change. A single
    dismiss right after page load is not enough: a second one reappearing after "Begin!" was
    confirmed to silently eat the forced class-tile click that ran just before it (the click
    landed on the still-present consent backdrop instead), leaving the default class selected
    instead of the one actually requested: caught by comparing the resulting Current Spec text
    against what was asked for (see onboard_if_needed). Callers should call this defensively
    before every click that might otherwise land on a consent modal, not just once. A no-op if
    no consent modal is present.
    """
    accept_button = page.locator("text=Accept")
    for _ in range(3):
        try:
            await accept_button.first.click(timeout=3000)
            await page.wait_for_timeout(500)
        except PlaywrightTimeoutError:
            return


async def _click_with_consent_retry(
    page: Page,
    text: str,
    *,
    tries: int = 3,
    timeout: int = 8000,
    force: bool = False,
    locator: Locator | None = None,
) -> None:
    """Clicks `locator` (defaulting to the substring `text=` locator, see module docstring),
    retrying up to `tries` times with a fresh _dismiss_cookie_consent before each attempt --
    confirmed real that QE Live's consent modal can non-deterministically reappear at any click
    point in this flow (see _dismiss_cookie_consent's docstring), so a single dismiss-then-click
    isn't reliable enough on its own: a click occasionally still lands on a modal that reappeared
    in the brief window between the dismiss check and the click itself.

    `locator`, if given, overrides the default `text=` lookup entirely (still retried the same
    way): confirmed real (see _select_raid_difficulty) that a plain `text=` match isn't always
    safe even with `.first` -- an unrelated hidden/empty element earlier in DOM order can win the
    match, so a caller that knows the target's real tag (e.g. a `<button>`) should scope to that
    instead of trusting substring text search alone.
    """
    locator = locator or page.locator(f"text={text}").first
    last_exc: PlaywrightTimeoutError | None = None
    for _ in range(tries):
        await _dismiss_cookie_consent(page)
        try:
            await locator.click(timeout=timeout, force=force)
            return
        except PlaywrightTimeoutError as exc:
            last_exc = exc
    raise QeSimFailedError(
        f"Could not click {text!r} after {tries} attempts: {last_exc}"
    ) from last_exc


async def onboard_if_needed(page: Page, wow_class: str, spec: str) -> None:
    """Navigates `page` to QE_LIVE_URL and clears its onboarding modal (era/class tile/"BEGIN!")
    if this is a fresh browser context showing it: a no-op (beyond the navigation) otherwise.
    `wow_class`/`spec` select which class tile to click via HEALER_SPEC_TILES; the "World of
    Warcraft: Midnight" era tile is already the default selection, so it's never clicked.

    Owns its own navigation (rather than expecting the caller to `page.goto` first) the same way
    bot/raidbots_automation.py:submit_paste_job does: a real omitted-goto bug during this
    module's own testing (a caller assumed onboard_if_needed would land on a real page and never
    navigated at all) manifested as every later click in the flow timing out against a blank
    page, which looked identical to the consent-modal races documented elsewhere in this module
    and cost real time to tell apart; owning the navigation here removes that whole failure mode.

    Dismisses the cookie-consent modal at every step that could otherwise be silently intercepted
    by it (see _dismiss_cookie_consent), and verifies the resulting "Current Spec" nav text
    actually matches `spec`/`wow_class` before returning: raises loudly instead of silently
    proceeding against the wrong character's spec if a swallowed click left the wrong (usually
    default) tile selected.
    """
    await page.goto(QE_LIVE_URL, timeout=PAGE_LOAD_TIMEOUT_MS)
    await page.wait_for_timeout(2000)
    await _dismiss_cookie_consent(page)

    begin_button = page.locator("text=Begin!")
    try:
        await begin_button.wait_for(state="visible", timeout=5000)
    except PlaywrightTimeoutError:
        return  # Not a fresh context: already onboarded (shouldn't happen with new_context()
        # per raider, but harmless either way).

    tile_text = HEALER_SPEC_TILES.get((wow_class, spec))
    if tile_text is None:
        raise QeNonHealerSpecError(f"{spec} {wow_class} has no QE Live class tile.")

    await _dismiss_cookie_consent(page)
    # .last, not .first: confirmed real that a tile's own text (e.g. "MONK") also matches
    # elsewhere on the page behind the modal (the "Current Spec" nav dropdown, saved-character
    # cards), and those non-tile matches consistently resolve first in document order.
    await page.locator(f"text={tile_text}").last.click(force=True, timeout=10000)

    await _dismiss_cookie_consent(page)
    await begin_button.click(force=True, timeout=10000)
    await page.wait_for_timeout(1500)
    await _dismiss_cookie_consent(page)

    # Scoped to the "Current Spec" nav dropdown specifically (via its aria-labelledby
    # association), NOT a page-wide get_by_text: confirmed real that a generic text search for
    # e.g. "Mistweaver Monk" also matches that spec's demo character card further down the same
    # page, which stays present regardless of which class tile was actually selected, so it would
    # make this check a false positive no matter what onboarding actually selected.
    current_spec_value = page.locator('[aria-labelledby="class-select-label"]')
    try:
        actual_spec_text = (await current_spec_value.inner_text()).strip()
    except PlaywrightTimeoutError as exc:
        raise QeSimFailedError(
            "Could not read QE Live's Current Spec dropdown after onboarding."
        ) from exc
    expected_spec_text = f"{spec} {wow_class}"
    if actual_spec_text.lower() != expected_spec_text.lower():
        raise QeSimFailedError(
            f"Onboarding selected {actual_spec_text!r}, not {expected_spec_text!r}: a "
            "consent modal or other overlay likely intercepted the class tile click."
        )


async def _set_checkbox_by_label(page: Page, label_text: str, checked: bool) -> None:
    """QE Live renders checkboxes as an MUI FormControlLabel (a native `<input type="checkbox">`
    wrapped in a styled control, next to its label text in the same `<label>` element): located
    by the label text, not a name/id attribute, since none is documented for this form. Checks
    the current state first rather than always clicking, since "Upgrade Vault to Max Level" is
    already checked by default and a blind click would wrongly uncheck it.
    """
    container = page.locator(f"label:has-text('{label_text}')")
    checkbox = container.locator('input[type="checkbox"]')
    is_checked = await checkbox.is_checked()
    if is_checked != checked:
        await checkbox.click(force=True)


async def import_gear(page: Page, simc_text: str) -> None:
    """Pastes `simc_text` into QE Live's "Import Gear" modal and submits it, ticking both
    "Upgrade ALL to Max Level" (unchecked by default) and "Upgrade Vault to Max Level" (checked
    by default, ticked defensively too): both are required, confirmed real that leaving either
    unset under-configures the import (see module docstring).
    """
    try:
        await _click_with_consent_retry(page, "Import Gear")
        # :visible, not .last: confirmed real that this can resolve to two textareas (a
        # hidden, readonly, aria-hidden a11y decoy plus the genuine visible input), and which one
        # ends up last in DOM order isn't consistent run to run, so .last sometimes grabbed the
        # decoy and every following click/fill on it silently failed.
        textarea = page.locator("div:has-text('Import String') textarea:visible").first
        await textarea.click(timeout=10000)
        await textarea.fill(simc_text)

        await _set_checkbox_by_label(page, "Upgrade ALL to Max Level", True)
        await _set_checkbox_by_label(page, "Upgrade Vault to Max Level", True)

        await _click_with_consent_retry(page, "Submit")
    except PlaywrightTimeoutError as exc:
        raise QeSimFailedError(f"Could not import gear: {exc}") from exc

    # No explicit "import finished" signal is exposed (the modal just closes and the character
    # card updates): a short fixed wait matches what was confirmed reliable during manual
    # testing, avoiding a made-up selector for "modal closed" that could break silently.
    await page.wait_for_timeout(2500)


_FIND_ELEMENT_AFTER_HEADING_JS = """([headingText, selector]) => {
    const headings = Array.from(document.querySelectorAll('h5'));
    const idx = headings.findIndex(h => h.textContent.includes(headingText));
    if (idx === -1) return null;
    const heading = headings[idx];
    const nextHeading = headings[idx + 1] || null;
    const candidates = Array.from(document.querySelectorAll(selector));
    const inRange = candidates.filter(el => {
        const afterHeading = heading.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING;
        const beforeNext = !nextHeading
            || (el.compareDocumentPosition(nextHeading) & Node.DOCUMENT_POSITION_FOLLOWING);
        return afterHeading && beforeNext;
    });
    return inRange.length ? inRange[inRange.length - 1] : null;
}"""


async def _find_element_after_heading(page: Page, heading_text: str, css_selector: str):
    """Returns the last element matching `css_selector` that appears in DOM order between the
    `<h5>` heading whose text contains `heading_text` and the next `<h5>` heading (or the end of
    the page, if `heading_text` is the last section) -- `None` if no such heading or element is
    found. Used instead of a page-wide element index (see module docstring) so a lookup for one
    section's control survives QE Live changing how many matching elements another section has.
    """
    handle = await page.evaluate_handle(
        _FIND_ELEMENT_AFTER_HEADING_JS, [heading_text, css_selector]
    )
    return handle.as_element()


async def _select_max_mythic_plus_key_level(page: Page) -> None:
    """Clicks the highest tile ("+10" as of 2026-08-17) in the Mythic+ Key Level
    MuiToggleButtonGroup, unless it's already selected (see module docstring for why this is a
    button click, not a slider drag).
    """
    button = await _find_element_after_heading(
        page, "Mythic+ Key Level", "button.MuiToggleButton-root"
    )
    if button is None:
        raise QeSimFailedError("Could not find the Mythic+ Key Level control.")
    already_pressed = await button.get_attribute("aria-pressed")
    if already_pressed != "true":
        await button.click(force=True)


async def _drive_crafted_gear_slider_to_max(page: Page) -> None:
    """Focuses the Crafted Gear section's `input[type="range"]` and presses ArrowRight
    repeatedly to drive it to its own max: NOT `End`, which was confirmed live to move the
    slider only one step regardless of starting position (a site quirk in how QE Live's
    controlled-input re-render fights the browser's native jump-to-max behavior). Safe to call on
    a slider that's already at max: extra ArrowRight presses past the ceiling are no-ops.
    """
    slider = await _find_element_after_heading(
        page, "Crafted Gear", 'input[type="range"]'
    )
    if slider is None:
        raise QeSimFailedError("Could not find the Crafted Gear item-level slider.")
    await slider.focus()
    for _ in range(_SLIDER_MAX_ARROW_PRESSES):
        await page.keyboard.press("ArrowRight")
        await page.wait_for_timeout(80)


# QE Live's own "Secondaries" dropdown (crafted gear's selectable secondary-stat pair) only
# offers 6 unordered pairs of the 4 secondary stats, spelling "Versatility" out in full and
# joining with " / " (confirmed live by opening the dropdown with a headless browser and reading
# its rendered `li[role="option"]` list) -- unlike Raidbots' PREFERRED_STATS_OPTIONS, which lists
# all 12 *ordered* pairs using "Vers". Keyed by frozenset so either order of a
# DroptimizerCraftedStatsPreset.preferred_stats value (e.g. both "Vers/Crit" and "Crit/Vers")
# resolves to the same QE option text.
_QE_SECONDARIES_OPTIONS: dict[frozenset[str], str] = {
    frozenset({"Crit", "Mastery"}): "Crit / Mastery",
    frozenset({"Crit", "Haste"}): "Crit / Haste",
    frozenset({"Crit", "Versatility"}): "Crit / Versatility",
    frozenset({"Haste", "Mastery"}): "Haste / Mastery",
    frozenset({"Haste", "Versatility"}): "Haste / Versatility",
    frozenset({"Mastery", "Versatility"}): "Mastery / Versatility",
}


def _qe_secondaries_option_text(preferred_stats: str) -> str:
    """Converts a DroptimizerCraftedStatsPreset.preferred_stats value (bot.raidbots_automation's
    PREFERRED_STATS_OPTIONS format, e.g. "Crit/Haste" or "Vers/Mastery") to the matching QE Live
    "Secondaries" dropdown option text (see _QE_SECONDARIES_OPTIONS). Raises QeSimFailedError if
    `preferred_stats` doesn't parse into two of the 4 known secondary stats: shouldn't happen
    since /settings/'s form only ever writes a PREFERRED_STATS_OPTIONS value, but this is talking
    to a third-party site's UI, so a value it can't map is treated as a configuration error rather
    than silently skipped.
    """
    stats = {
        s.strip().replace("Vers", "Versatility") for s in preferred_stats.split("/")
    }
    option_text = _QE_SECONDARIES_OPTIONS.get(frozenset(stats))
    if option_text is None:
        raise QeSimFailedError(
            f"Preferred stats {preferred_stats!r} has no matching QE Live Secondaries option."
        )
    return option_text


async def _select_secondary_stats(page: Page, preferred_stats: str) -> None:
    """Sets the "Secondaries" MUI Select shown on the Upgrade Finder panel (crafted gear's
    selectable secondary-stat pair) to the option matching `preferred_stats` (see
    _qe_secondaries_option_text). A native MUI Select, unlike Raidbots' react-select combobox:
    its `role="button"` control opens a real `<li role="option">` listbox on click.

    The opening click is deliberately NOT `force=True`, unlike most other clicks in this module:
    confirmed live (2026-08-17) that a forced click on this control no longer opens the listbox
    at all (the option `<li>`s never render), while a plain, actionability-checked click does --
    the opposite of _select_raid_difficulty's own tile click, which does need `force=True`. Not
    yet understood why the two controls differ, just confirmed live which each one needs.
    """
    option_text = _qe_secondaries_option_text(preferred_stats)
    control = page.locator(
        "xpath=//label[contains(text(), 'Secondaries')]"
        "/following-sibling::div[contains(@class, 'MuiInputBase-root')]"
        "//div[@role='button']"
    )
    if await control.count() == 0:
        raise QeSimFailedError("Could not find the 'Secondaries' dropdown.")
    await control.first.click(timeout=10000)
    option = page.locator(f"li[role='option']:has-text('{option_text}')")
    try:
        await option.first.wait_for(state="visible", timeout=PAGE_LOAD_TIMEOUT_MS // 2)
    except PlaywrightTimeoutError as exc:
        raise QeSimFailedError(
            f"'Secondaries' option {option_text!r} never appeared."
        ) from exc
    await option.first.click(force=True)


# The two options QE Live's Optional Settings > "Upgrade Finder" dropdown offers (confirmed live
# 2026-08-17): "Show % Upgrade" is the page's own default on every fresh visit (never selected
# explicitly), "Show HPS" is opted into via _select_upgrade_finder_display_mode for a second pass
# over the same configuration (see scripts/run_qe_upgrade_finder.py).
UPGRADE_FINDER_DISPLAY_MODES = ("Show % Upgrade", "Show HPS")


async def _select_upgrade_finder_display_mode(page: Page, mode: str) -> None:
    """Sets Optional Settings > "Upgrade Finder"'s display-mode dropdown (see
    UPGRADE_FINDER_DISPLAY_MODES) to `mode`, a no-op if it's already selected.

    Unlike every other Upgrade Finder control, this one lives inside the "Optional Settings"
    MUI Accordion, collapsed by default on every fresh visit to the page (confirmed live via
    `MuiCollapse-hidden`): expanded here (once, idempotently -- re-clicking an already-expanded
    accordion header would collapse it again) by checking the dropdown control's own visibility
    rather than tracking expand state separately. The opening click on the dropdown itself is
    deliberately NOT `force=True`, same rationale as _select_secondary_stats's own control.
    """
    control = page.locator(
        "xpath=//label[contains(text(), 'Upgrade Finder')]"
        "/following-sibling::div[contains(@class, 'MuiInputBase-root')]"
        "//div[@role='button']"
    )
    if not await control.first.is_visible():
        await _click_with_consent_retry(page, "Optional Settings")
        await page.wait_for_timeout(500)
    if await control.count() == 0:
        raise QeSimFailedError(
            "Could not find the 'Upgrade Finder' display-mode dropdown."
        )

    current_text = (await control.first.inner_text()).strip()
    if current_text == mode:
        return

    await control.first.click(timeout=10000)
    option = page.locator(f"li[role='option']:has-text('{mode}')")
    try:
        await option.first.wait_for(state="visible", timeout=PAGE_LOAD_TIMEOUT_MS // 2)
    except PlaywrightTimeoutError as exc:
        raise QeSimFailedError(
            f"Upgrade Finder display-mode option {mode!r} never appeared."
        ) from exc
    await option.first.click(force=True)


RAID_DIFFICULTIES = ("Mythic", "Heroic")


async def _select_raid_difficulty(page: Page, raid_difficulty: str) -> None:
    """Clicks the `raid_difficulty` ('Mythic' or 'Heroic', see RAID_DIFFICULTIES) tile in the
    "Raid Difficulty" section.

    Confirmed real via a live click-through that this is a genuine single-select tile row (LFR/
    Normal/Heroic/Mythic, "Select a difficulty to check for upgrades."), NOT the "up to two"
    multi-select toggle group an earlier version of this function assumed (see git history):
    clicking "Heroic" was directly observed to deselect "Mythic", not add to it. That stale
    assumption meant every automated run only ever reflected whichever difficulty happened to be
    QE Live's own default (confirmed still Mythic) regardless of what officers actually wanted,
    which is why scripts/run_qe_upgrade_finder.py now submits one run per difficulty explicitly
    rather than trusting a single default run to cover both.

    Scoped to a `<button>` element (confirmed live this is the real tile's tag), NOT a bare
    `text=` substring match: confirmed real that plain `text=raid_difficulty` resolves `.first`
    to a hidden, empty `<h6>` that happens to sit earlier in DOM order than the actual visible
    button (some MUI portal/tooltip decoy, not the difficulty tile at all), so every click
    silently timed out waiting for that decoy to become visible/stable. A bare substring match
    against "Mythic+ Key Level" (the section heading just below the tile row, also not a
    `<button>`) is excluded the same way.
    """
    locator = page.locator(f'button:has-text("{raid_difficulty}")').first
    await _click_with_consent_retry(page, raid_difficulty, locator=locator)


# QE Live's own logo, a real `<a href="/live/">` in the header on every page (confirmed live,
# including the `/upgradereport/<id>` results page, which has no "Upgrade Finder" nav tile of its
# own): used by _navigate_to_upgrade_finder_page as the only confirmed-live way back to the
# homepage from a results page without a hard page reload.
_QE_LOGO_HOME_LINK_SELECTOR = 'a[href="/live/"]'


async def _navigate_to_upgrade_finder_page(page: Page) -> None:
    """Gets `page` onto the Upgrade Finder configuration page (`/upgradefinder`), a no-op if
    already there, by clicking real in-app nav elements only -- never `page.goto`.

    Confirmed live (2026-08-17) that QE Live keeps a raider's imported gear only in client-side
    JS runtime memory, not anything persisted server-side/localStorage until "Go!" is clicked: a
    `page.goto`, being a genuine full page reload, wipes that memory unconditionally, landing back
    on "Import your gear via the 'Import Gear' button above" with `Go!` disabled every time, no
    matter how long after import it's issued (ruling out the initial suspicion that this was a
    race with some async persistence step). An in-app navigation (a real click on a `<Link>`-
    backed element) is the only kind of navigation that survives with gear intact.

    RAID_DIFFICULTIES' 2nd call onward lands here already on a `/upgradereport/<id>` page (see
    submit_and_capture_result), which was confirmed live to have no "Upgrade Finder" nav tile of
    its own (its header is a stripped-down variant with only "Import Gear" and the spec picker):
    routed via the QE Live logo link (see _QE_LOGO_HOME_LINK_SELECTOR), confirmed live to be a
    real in-app link back to the homepage on every page including this one, then the normal
    "Upgrade Finder" tile click from there.
    """
    if page.url.rstrip("/").endswith("upgradefinder"):
        return
    if "/upgradereport/" in page.url:
        await _dismiss_cookie_consent(page)
        await page.locator(_QE_LOGO_HOME_LINK_SELECTOR).first.click(timeout=10000)
        await page.wait_for_timeout(1000)
    await _click_with_consent_retry(page, "Upgrade Finder")
    await page.wait_for_timeout(1500)
    await _dismiss_cookie_consent(page)


async def configure_upgrade_finder(
    page: Page,
    raid_difficulty: str,
    preferred_stats: str | None = None,
    display_mode: str = "Show % Upgrade",
) -> None:
    """Navigates to the Upgrade Finder page and configures it for the automated run: the
    requested Raid Difficulty tile (see _select_raid_difficulty), Mythic+ Key Level driven to
    true max (NOT the default), and Crafted Gear driven to max defensively (already the default,
    and safe to re-drive since a range slider just clamps at its ceiling).

    Delegates the actual navigation to _navigate_to_upgrade_finder_page (real in-app clicks only,
    never `page.goto`, and routed via the QE Live logo on RAID_DIFFICULTIES' 2nd call onward): see
    that function's docstring for why.

    `preferred_stats`, if given (a DroptimizerCraftedStatsPreset.preferred_stats value for the
    raider's class+spec, same preset reused from Raidbots automation, see
    _qe_secondaries_option_text), overrides the "Secondaries" dropdown via _select_secondary_stats.
    Left alone (QE Live's own per-spec default) when None: unlike Raidbots' Preferred Stats, this
    one does vary sensibly by spec on its own, so a raider with no configured preset is fine left
    on QE's default rather than forced onto some page-wide fallback.

    `display_mode` (see UPGRADE_FINDER_DISPLAY_MODES) is set explicitly on every call, not just
    when it differs from the page's own default: whether Optional Settings' dropdown selection
    survives _navigate_to_upgrade_finder_page's in-app navigation back from a report page isn't
    confirmed either way, and _select_upgrade_finder_display_mode is already a no-op when the
    requested mode is already selected, so asserting it unconditionally here is free when it's
    already correct and correct either way when it isn't. Callers needing both display modes for
    the same raid_difficulty (see scripts/run_qe_upgrade_finder.py) call this function twice, once
    per mode, and merge the two scrape_upgrades_by_slot results themselves.

    Playstyle is deliberately left untouched, NOT clicked defensively: confirmed real (across two
    different real healer characters) that it already defaults to a sensible per-spec value.
    """
    try:
        await _navigate_to_upgrade_finder_page(page)
        await _select_raid_difficulty(page, raid_difficulty)
        await _select_max_mythic_plus_key_level(page)
        await _drive_crafted_gear_slider_to_max(page)
        if preferred_stats:
            await _select_secondary_stats(page, preferred_stats)
        await _select_upgrade_finder_display_mode(page, display_mode)
    except PlaywrightTimeoutError as exc:
        raise QeSimFailedError(f"Could not configure Upgrade Finder: {exc}") from exc


async def submit_and_capture_result(page: Page) -> tuple[dict, str | None]:
    """Clicks "GO!" and returns `(payload, report_id)`: `payload` is the parsed JSON body of the
    `addUpgradeReport.php` POST the click triggers, if one arrives within
    RESULT_CAPTURE_TIMEOUT_MS -- QE Live's own telemetry upload of the full computed result,
    captured via a request listener registered before the click since it's an outgoing request,
    not a fetchable response (see module docstring). `report_id` is parsed (QE_REPORT_ID_RE) from
    `page.url` once it's navigated to the resulting `/upgradereport/<id>` page.

    Both are best-effort, independently of each other: `payload` is `{}` on a capture timeout
    rather than raising, since scrape_upgrades_by_slot below (not this payload) is the actual
    source of truth for QeUpgradeFinderSim.results as of the DOM-scraping rework (this POST body
    has no slot and no boss/dungeon attribution: see that function's docstring) -- only
    `timeCreated`/`ufSettings` are still sourced from here, both non-essential context.
    `report_id` is `None` if that navigation doesn't resolve in time: a report-id capture hiccup
    must never block ingestion of the DOM-scraped results, which don't depend on it either (it
    only feeds QeUpgradeFinderSim.mythic_report_id/heroic_report_id, used by /admin/'s "Upload to
    wowaudit" button). Still raises if the "Go!" click itself fails, since that means the sim
    never even started and there's nothing to scrape afterward either.
    """
    loop = asyncio.get_running_loop()
    result_future: asyncio.Future[dict] = loop.create_future()

    def on_request(request):
        if _UPGRADE_REPORT_URL_FRAGMENT in request.url and not result_future.done():
            try:
                payload = json.loads(request.post_data or "{}")
            except json.JSONDecodeError:
                result_future.set_result({})
                return
            result_future.set_result(payload)

    page.on("request", on_request)
    try:
        await _click_with_consent_retry(page, "Go!", force=True)
        try:
            payload = await asyncio.wait_for(
                result_future, timeout=RESULT_CAPTURE_TIMEOUT_MS / 1000
            )
        except (PlaywrightTimeoutError, TimeoutError):
            log.warning(
                "QE Live never produced an addUpgradeReport.php payload within %ss: "
                "continuing with DOM-scraped results only.",
                RESULT_CAPTURE_TIMEOUT_MS // 1000,
            )
            payload = {}
    finally:
        page.remove_listener("request", on_request)

    try:
        await page.wait_for_url(
            re.compile(r"upgradereport/"), timeout=RESULT_CAPTURE_TIMEOUT_MS
        )
    except PlaywrightTimeoutError:
        log.warning("QE Live never navigated to a /upgradereport/<id> URL after Go!.")
        return payload, None
    match = QE_REPORT_ID_RE.search(page.url)
    return payload, match.group(1) if match else None


# QE Live's own "Upgrades By Slot" tab label -> this repo's slot slugs (see
# bot/cogs/sync_kills.py:_SLOT_SLUGS / web/routers/raid.py:SLOT_ORDER). Ring/Trinkets/Weapons
# are QE's own single generic buckets: confirmed live QE doesn't distinguish finger1/finger2 or
# trinket1/trinket2 the way an equipped-item response does (a candidate ring is just "a ring"),
# so those map to a generic "finger"/"trinket" slug rather than the paired ones DroptimizerSim
# uses; callers comparing against RaiderCurrentGear need to check both paired slots, same idea as
# web/routers/raid.py:_SLOT_PAIRS. "Off-Hands" (QE's own bucket for real off-hand items, e.g.
# caster off-hands/shields, confirmed distinct from "Weapons" in QE's own UI) maps directly to
# off_hand.
_QE_SLOT_SLUGS = {
    "Helm": "head",
    "Neck": "neck",
    "Shoulders": "shoulder",
    "Cape": "back",
    "Chest": "chest",
    "Bracers": "wrist",
    "Gloves": "hands",
    "Belt": "waist",
    "Legs": "legs",
    "Boots": "feet",
    "Ring": "finger",
    "Trinkets": "trinket",
    "Weapons": "main_hand",
    "Off-Hands": "off_hand",
}

# Extracts every slot accordion's candidate items directly from QE Live's own rendered DOM --
# confirmed live (see the "Wire QeUpgradeFinderSim..." plan's spike) that each item card is a
# real Wowhead link (`item=<id>` in the href), a real Blizzard icon path
# (`/live/Images/Icons/<icon>.jpg`), a plain-text name/item-level/upgrade-value, and a
# "Source: <boss/dungeon/profession name>" line (blank for some crafted/catalyst items): giving
# item_id/name/icon/item_level/value/source all in one place with zero Blizzard API calls
# needed, unlike the old addUpgradeReport.php-only approach (item_id only, name/icon resolved
# separately via a Blizzard API call per item). Runs entirely client-side via page.evaluate rather than
# chained Playwright locator calls per item: confirmed live this page renders ~190 candidate
# items across the 14 slots, and per-item locator round trips at that volume were noticeably
# slower than one JS pass returning structured JSON directly.
#
# `valueMatch` covers both of the Optional Settings > "Upgrade Finder" dropdown's display modes
# (see _select_upgrade_finder_display_mode) with one regex: "Show % Upgrade" (default) renders
# e.g. "+3.19%"/"-1.05%", "Show HPS" renders the same badge as a bare signed integer, e.g.
# "+9575"/"+0" (confirmed live, no "%" suffix in that mode). The 2nd alternative's required
# leading `[+-]` is what keeps this from ever matching the unsigned plain item-level number
# (`ilvlMatch` above) that appears earlier in the same card's text.
_EXTRACT_SLOT_ITEMS_JS = r"""
() => {
  const results = [];
  const accordions = document.querySelectorAll('.MuiAccordion-root');
  for (const acc of accordions) {
    const summary = acc.querySelector('.MuiAccordionSummary-root');
    if (!summary) continue;
    const headerMatch = summary.innerText.trim().match(/^(.*?)\s*-\s*\d+\s*Upgrades?$/i);
    if (!headerMatch) continue;
    const slotLabel = headerMatch[1].trim();
    const details = acc.querySelector('.MuiAccordionDetails-root');
    if (!details) continue;
    for (const link of details.querySelectorAll('a[href*="wowhead.com"]')) {
      const idMatch = (link.getAttribute('href') || '').match(/item=(\d+)/);
      if (!idMatch) continue;
      const card = link.closest('.MuiCard-root');
      if (!card) continue;
      const img = link.querySelector('img');
      const nameEl = card.querySelector('h6');
      const cardText = card.innerText;
      const ilvlMatch = cardText.match(/^\s*(\d+)/);
      const valueMatch = cardText.match(/([+-]?\d+(\.\d+)?%|[+-]\d+(\.\d+)?)/);
      const sourceMatch = cardText.match(/Source:\s*(.*)/);
      results.push({
        slot_label: slotLabel,
        item_id: parseInt(idMatch[1], 10),
        name: nameEl ? nameEl.innerText.trim() : null,
        icon: img ? img.getAttribute('src') : null,
        item_level: ilvlMatch ? parseInt(ilvlMatch[1], 10) : null,
        value_text: valueMatch ? valueMatch[0] : null,
        source: sourceMatch ? sourceMatch[1].trim() : "",
      });
    }
  }
  return results;
}
"""


def _parse_value_text(value_text: str | None) -> float:
    """Parses a candidate's scraped upgrade-value badge (see _EXTRACT_SLOT_ITEMS_JS's
    `valueMatch`) to a plain float: a trailing "%" (Show % Upgrade mode) is stripped if present,
    a bare signed integer (Show HPS mode) parses as-is.
    """
    if not value_text:
        return 0.0
    return float(value_text.rstrip("%"))


async def scrape_upgrades_by_slot(page: Page) -> list[dict]:
    """Navigates to QE Live's "Upgrades By Slot" tab, expands every one of its 14 slot
    accordions (all start collapsed), and returns every candidate item across every slot as
    `[{item_id, name, icon, item_level, perc_diff, slot, source}, ...]`: the source of truth
    for QeUpgradeFinderSim.results (see _EXTRACT_SLOT_ITEMS_JS's docstring for why this replaced
    the old addUpgradeReport.php-only approach). Confirmed live this tab's per-slot candidate
    list already spans every drop_loc (Raid/Dungeon/Crafted/Delves) QE Live knows about, not just
    one: so unlike the old RAID/DUNGEON/CRAFTED/DELVES tabs, this single tab is a complete
    result set on its own.

    `perc_diff` reflects whichever of Optional Settings > "Upgrade Finder"'s two display modes
    was active when "Go!" was last clicked (see _select_upgrade_finder_display_mode): a genuine
    percent in the default "Show % Upgrade" mode, or a raw HPS number in "Show HPS" mode --
    callers that need both call this function once per mode and merge the two result sets
    themselves (see scripts/run_qe_upgrade_finder.py), since a single page visit only ever
    reflects one mode's numbers at a time.

    Must be called after either submit_and_capture_result (i.e. after "Go!" has actually computed
    a result) or a direct page.goto of an existing report's own shareable URL (see
    fetch_qe_report_summary's docstring): confirmed live that reloading a saved report's URL
    fresh lands straight on this same fully-populated results view with no re-submission needed;
    calling this before either would just expand a stale/empty results view.
    """
    await _dismiss_cookie_consent(page)
    await _click_with_consent_retry(page, "Upgrades By Slot")
    await page.wait_for_timeout(1500)
    await _dismiss_cookie_consent(page)

    headers = page.locator(".MuiAccordionSummary-root")
    header_count = await headers.count()
    for i in range(header_count):
        try:
            await headers.nth(i).click(force=True, timeout=5000)
            await page.wait_for_timeout(200)
        except (PlaywrightTimeoutError, PlaywrightError) as exc:
            # A single slot failing to expand shouldn't blank out every other slot's results.
            # `force=True` still attempts to scroll the target into view first and raises a
            # plain PlaywrightError (not PlaywrightTimeoutError) if that scroll can't bring it
            # fully into the viewport -- confirmed live once ~12 of the 14 accordions are
            # already expanded (each expansion adds real height with no virtualization), the
            # page is tall enough that a later accordion's own scroll-into-view attempt can fail
            # outright rather than time out. Both exception types are equally a "couldn't expand
            # this one slot" outcome, not a reason to fail the whole scrape.
            log.warning(
                "Could not expand slot accordion %s of %s: %s", i, header_count, exc
            )

    raw_items = await page.evaluate(_EXTRACT_SLOT_ITEMS_JS)
    items = []
    for entry in raw_items:
        slot = _QE_SLOT_SLUGS.get(entry["slot_label"])
        if slot is None:
            log.warning("Unrecognized QE Live slot label %r.", entry["slot_label"])
            continue
        items.append(
            {
                "item_id": entry["item_id"],
                "name": entry["name"],
                "icon": entry["icon"].rsplit("/", 1)[-1].removesuffix(".jpg")
                if entry["icon"]
                else None,
                "item_level": entry["item_level"],
                "perc_diff": _parse_value_text(entry["value_text"]),
                "slot": slot,
                "source": entry["source"],
            }
        )
    return items


def extract_qe_report_id(url_or_id: str) -> str | None:
    """Accepts either a full QE Live report URL
    (`https://questionablyepic.com/live/upgradereport/<id>`) or a bare report id: same
    convention as bot/raidbots_client.py:extract_report_id.
    """
    value = url_or_id.strip()
    match = QE_REPORT_ID_RE.search(value)
    if match:
        return match.group(1)
    if re.fullmatch(r"[A-Za-z0-9]+", value):
        return value
    return None


async def fetch_qe_report_summary(client: httpx.AsyncClient, report_id: str) -> dict:
    """Returns `{character_name, spec, simmed_at}` for an existing QE Live report, via a plain
    GET to `getUpgradeReport.php`: confirmed live this is a real, persisted, publicly-readable
    JSON API keyed by the same opaque id in the report's own shareable URL (no auth, same
    "anyone with the link can read it" shape as Raidbots' data.json), not just a client-rendered
    React page. The response body is itself a JSON-encoded string (confirmed live: `resp.json()`
    returns a `str`, not a `dict`), so it needs a second `json.loads` to get the real object.

    Only used for attribution (matching a roster raider by `playername`) and `simmed_at`: slot/
    source/tier data still needs scrape_report_by_id, since this payload has the same drop_loc/
    dropDifficulty-only shape as the addUpgradeReport.php POST body (see QeUpgradeFinderSim's
    docstring), not the richer "Upgrades By Slot" tab data.
    """
    resp = await client.get(
        "https://questionablyepic.com/api/getUpgradeReport.php",
        params={"reportID": report_id},
        timeout=30,
    )
    if resp.status_code == 404:
        raise QeReportNotFoundError(f"QE Live report {report_id!r} not found.")
    resp.raise_for_status()
    try:
        data = json.loads(resp.json())
    except (json.JSONDecodeError, TypeError) as exc:
        raise QeReportNotFoundError(
            f"QE Live report {report_id!r} returned an unexpected response."
        ) from exc
    if not data.get("playername"):
        raise QeReportNotFoundError(f"QE Live report {report_id!r} not found.")
    return {
        "character_name": data["playername"],
        "spec": data.get("spec"),
        "simmed_at": data.get("timeCreated"),
    }


async def scrape_report_by_id(report_id: str) -> list[dict]:
    """Launches its own standalone browser, navigates directly to an existing QE Live report's
    shareable URL, and returns scrape_upgrades_by_slot's result: the manual-paste equivalent of
    the full onboard/import/configure/submit flow scripts/run_qe_upgrade_finder.py drives for an
    automated run, since a report that already exists needs none of that (confirmed live:
    reloading the URL fresh lands straight on the populated "Upgrades By Slot" tab). Self-contained
    (owns its own `async_playwright()`/browser lifecycle) since, unlike the automated flow, a
    manual paste from /raid/'s BIS tab has no existing page/context to reuse.

    Unlike the automated flow, this never gets a `hps_diff` merge pass: an existing report's URL
    reflects whichever single display mode was active when it was originally submitted (see
    UPGRADE_FINDER_DISPLAY_MODES), and there's no gear/config left to resubmit a 2nd pass against
    from a read-only report page. `hps_diff` is left absent on every item this returns; callers
    default it to `0.0` (see web/routers/raid.py:_upsert_qe_sim/_healer_bis_drops) rather than
    treating it as an error, since the next automated run naturally overwrites it anyway.
    """
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        try:
            context = await browser.new_context(
                user_agent=BROWSER_USER_AGENT, viewport=BROWSER_VIEWPORT
            )
            page = await context.new_page()
            try:
                await page.goto(
                    f"{QE_LIVE_URL}upgradereport/{report_id}",
                    timeout=PAGE_LOAD_TIMEOUT_MS,
                )
            except PlaywrightTimeoutError as exc:
                raise QeSimFailedError(
                    f"QE Live report {report_id!r} did not load in time."
                ) from exc
            await page.wait_for_timeout(2000)
            return await scrape_upgrades_by_slot(page)
        finally:
            await browser.close()


# The 5 armor slots the class tier set can actually drop in: QE Live's own scraped items (see
# scrape_upgrades_by_slot above) have no tier flag at all, so it's resolved here via a Blizzard
# Item API lookup (bot/blizzard.py:fetch_item_tier), restricted to just these slots to avoid a
# wasted API call per candidate for slots that can never be tier (rings/trinkets/weapons/...).
# Same slugs as web/routers/raid.py:TIER_SLOTS, duplicated here rather than imported to keep this
# module free of any dependency on the web package (same rationale bot/raidbots_client.py gives
# for its own duplicate of this set).
TIER_ELIGIBLE_SLOTS = {"head", "shoulder", "chest", "hands", "legs"}


async def resolve_item_tier(
    cache: dict[int, bool], client: httpx.AsyncClient, token: str | None, item_id: int
) -> bool:
    """Resolves whether `item_id` is a class tier-set piece, memoized in `cache` for the lifetime
    of one caller (a script run, or one manual-paste request) since the same tier items repeat
    across every healer/report sharing a raid tier's item pool. Falls back to `False` if there's
    no Blizzard token or the lookup fails, rather than aborting over one item.
    """
    if item_id in cache:
        return cache[item_id]
    tier = False
    if token is not None:
        try:
            tier = await fetch_item_tier(client, token, item_id)
        except httpx.HTTPError as exc:
            log.warning("Could not resolve tier for item %s: %s", item_id, exc)
    cache[item_id] = tier
    return tier


async def annotate_tier(
    slot_items: list[dict],
    tier_cache: dict[int, bool],
    client: httpx.AsyncClient,
    token: str | None,
) -> list[dict]:
    """Adds a `tier` bool to every item in `slot_items` whose slot is tier-eligible (`False` for
    every other slot, no API call needed): see TIER_ELIGIBLE_SLOTS/resolve_item_tier.
    """
    return [
        {
            **item,
            "tier": (
                await resolve_item_tier(tier_cache, client, token, item["item_id"])
                if item["slot"] in TIER_ELIGIBLE_SLOTS
                else False
            ),
        }
        for item in slot_items
    ]
