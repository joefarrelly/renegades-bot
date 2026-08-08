"""Drives questionablyepic.com/live ("QE Live") with a headless browser (Playwright) to run its
healer-focused Upgrade Finder, since QE Live has no API of its own -- only a real browser session
clicking through its UI can produce a result.

Purely paste-driven, same idiom as bot/raidbots_automation.py: every submission pastes an
already-built SimC profile string for a real roster raider (scripts/run_qe_upgrade_finder.py
builds it from RaiderCurrentGear/Raider.race/Raider.level, shared/simc_profile.py) into QE's
"Import Gear" form. QE Live is healer-only (see HEALER_SPEC_TILES) and has no talent system of
its own (it uses a "Playstyle" dropdown that already defaults to a sensible per-spec value), so
unlike Raidbots this module never needs a talent string or a SimcTalentPreset lookup.

Experimental: this module has no DB access and is the only place that talks to QE Live's UI, so
it (plus scripts/run_qe_upgrade_finder.py, which calls it) can be deleted outright if this turns
out unreliable, with nothing elsewhere depending on it.

QE Live is a React (MUI) app with no server-rendered `<option>`/native controls for its sliders
or dropdowns -- selectors below were derived by loading the live site with a headless browser and
inspecting its rendered DOM/network traffic (real MUI class names, `input[type="range"]`
min/max/value attributes, the outgoing `addUpgradeReport.php` POST body), not guessed from the
visible UI alone:

- Every label/button lookup in this module uses the plain substring `text=` locator engine
  (`page.locator(f"text={label}")`, case-insensitive substring match), never `get_by_text` with an
  exact/regex match -- confirmed real that several of QE Live's real buttons ("Accept" on the
  consent modal, "Import Gear" in the top nav) don't resolve to a single clean text node an exact
  match can hit (likely a nested icon/span or extra whitespace), so an exact match silently finds
  nothing and times out with no error, while the same label matches fine via substring. Costly to
  rediscover (each occurrence looked like the flow itself was flaky, when it was actually always
  this one thing), so this convention is deliberate and should stay consistent if this module is
  extended.
- The onboarding modal (era/class tile/"BEGIN!") is a genuine blocking MUI modal (its backdrop
  intercepts every click on the page behind it, confirmed by a Playwright click timing out with
  "subtree intercepts pointer events") that only appears once per fresh browser context -- there
  is no login, so nothing persists it across contexts. Class tiles map 1:1 to a healer spec, not
  a class (see HEALER_SPEC_TILES).
- A separate cookie/ad-consent modal (also blocking) appears on first load of a fresh context, AND
  confirmed real to independently reappear again at multiple later points too (after "Begin!",
  before "Import Gear", before "Upgrade Finder", before "Go!" -- presumably an async CMP
  re-rendering on each SPA route change) -- a single dismiss right after page load is nowhere near
  enough. Every function in this module calls _dismiss_cookie_consent defensively immediately
  before its own first click, since a swallowed click lands silently on the modal's backdrop
  instead of the intended element with no exception raised, and this was confirmed to happen at
  every one of those points during manual testing, not just onboarding.
- The Mythic+ Key Level slider is a real `<input type="range" min="0" max="13">` (index-based,
  13 marked breakpoints from 246 to 289 ilvl) -- confirmed against two different real characters
  that focusing it and pressing `End` only moves it one step (a site quirk fighting the native
  jump-to-max behavior, not per-character), while repeated `ArrowRight` presses reliably drive it
  to true max and clamp safely there. The Crafted Gear slider (input index 1) already defaults to
  max on its own, but is driven the same way defensively.
- Both "Upgrade ALL to Max Level" and "Upgrade Vault to Max Level" checkboxes in the Import Gear
  modal must be checked before Submit -- confirmed real that only "Upgrade Vault to Max Level" is
  checked by default, so a first pass that assumed both defaulted correctly under-configured every
  import (a real mistake caught during manual testing before this module was written).
- Clicking "GO!" fires `POST https://questionablyepic.com/api/addUpgradeReport.php` with the
  entire computed result as its JSON request body (QE's own telemetry/Hall-of-Fame upload) --
  this is the closest equivalent to Raidbots' fetchable data.json, except it's an outgoing
  request rather than a response, so it must be captured via a Playwright request listener
  registered before the click, not fetched afterward. Confirmed real this one payload covers
  every dropLoc (Raid/Dungeon/Crafted/Delves) at once regardless of which top-nav tab is active,
  so there's no need to click through DUNGEON/CRAFTED/DELVES separately.
"""

import asyncio
import json
import logging

from playwright.async_api import Page, TimeoutError as PlaywrightTimeoutError

log = logging.getLogger(__name__)


QE_LIVE_URL = "https://questionablyepic.com/live/"

# (wow_class, spec) -> the class tile's visible text on QE Live's onboarding screen. QE Live only
# ever shows these 7 tiles -- it's a healer-only tool, so this dict doubles as both the tile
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

# Number of ArrowRight presses to drive a slider from its lowest observed default toward max --
# confirmed live that 10 presses from index 6 (the Mythic+ Key Level slider's own default) reaches
# index 13 (true max) and clamps safely there; used for both sliders since the input silently
# stops moving once it hits its own max regardless of how many extra presses are sent.
_SLIDER_MAX_ARROW_PRESSES = 13


class QeSimFailedError(Exception):
    """Raised when a QE Live Upgrade Finder run doesn't produce a result within
    RESULT_CAPTURE_TIMEOUT_MS, or the page doesn't behave as expected (a field couldn't be found/
    set)."""


class QeNonHealerSpecError(QeSimFailedError):
    """Raised by the caller (scripts/run_qe_upgrade_finder.py) when a raider's
    (Raider.wow_class, Raider.sim_spec) isn't one of the 7 healer specs QE Live supports (see
    HEALER_SPEC_TILES) -- checked before a profile is even built, so a non-healer raider's run
    never opens a browser page at all. A subclass of QeSimFailedError, treated as a benign skip
    the same way Raidbots' NonDpsSpecError is."""


class QeMissingSimSpecError(QeSimFailedError):
    """Raised by the caller when a raider has no Raider.sim_spec set -- there's no way to know
    which QE Live class tile to pick without it. A subclass of QeSimFailedError, treated as a
    benign skip -- the fix is an officer setting Sim Spec in /raid/'s Roster tab, not retrying."""


class QeGearUnchangedError(QeSimFailedError):
    """Raised by the caller when a raider's current gear exactly matches
    shared.models.QeGearSnapshot's recorded signature: the existing result already reflects
    what's equipped, so resubmitting would just reproduce it. Checked before a profile is even
    built, so an unchanged raider's run never opens a browser page at all. A subclass of
    QeSimFailedError, treated as a benign skip the same way Raidbots' GearUnchangedError is."""


async def _dismiss_cookie_consent(page: Page) -> None:
    """QE Live shows a blocking ad/cookie-consent modal (its backdrop intercepts clicks on
    everything behind it, same as the onboarding modal) that can appear more than once in a
    single browser context -- confirmed real that a fresh context's first load *and* the
    navigation right after clicking "Begin!" can each independently trigger the consent tool to
    (re-)render, presumably an async CMP re-initializing on the SPA route change. A single
    dismiss right after page load is not enough: a second one reappearing after "Begin!" was
    confirmed to silently eat the forced class-tile click that ran just before it (the click
    landed on the still-present consent backdrop instead), leaving the default class selected
    instead of the one actually requested -- caught by comparing the resulting Current Spec text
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
    page: Page, text: str, *, tries: int = 3, timeout: int = 8000, force: bool = False
) -> None:
    """Clicks the element matched by the substring `text=` locator (see module docstring),
    retrying up to `tries` times with a fresh _dismiss_cookie_consent before each attempt --
    confirmed real that QE Live's consent modal can non-deterministically reappear at any click
    point in this flow (see _dismiss_cookie_consent's docstring), so a single dismiss-then-click
    isn't reliable enough on its own: a click occasionally still lands on a modal that reappeared
    in the brief window between the dismiss check and the click itself.
    """
    locator = page.locator(f"text={text}").first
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
    if this is a fresh browser context showing it -- a no-op (beyond the navigation) otherwise.
    `wow_class`/`spec` select which class tile to click via HEALER_SPEC_TILES; the "World of
    Warcraft: Midnight" era tile is already the default selection, so it's never clicked.

    Owns its own navigation (rather than expecting the caller to `page.goto` first) the same way
    bot/raidbots_automation.py:submit_paste_job does -- a real omitted-goto bug during this
    module's own testing (a caller assumed onboard_if_needed would land on a real page and never
    navigated at all) manifested as every later click in the flow timing out against a blank
    page, which looked identical to the consent-modal races documented elsewhere in this module
    and cost real time to tell apart; owning the navigation here removes that whole failure mode.

    Dismisses the cookie-consent modal at every step that could otherwise be silently intercepted
    by it (see _dismiss_cookie_consent), and verifies the resulting "Current Spec" nav text
    actually matches `spec`/`wow_class` before returning -- raises loudly instead of silently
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
        return  # Not a fresh context -- already onboarded (shouldn't happen with new_context()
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
    # association), NOT a page-wide get_by_text -- confirmed real that a generic text search for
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
            f"Onboarding selected {actual_spec_text!r}, not {expected_spec_text!r} -- a "
            "consent modal or other overlay likely intercepted the class tile click."
        )


async def _set_checkbox_by_label(page: Page, label_text: str, checked: bool) -> None:
    """QE Live renders checkboxes as an MUI FormControlLabel (a native `<input type="checkbox">`
    wrapped in a styled control, next to its label text in the same `<label>` element) -- located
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
    by default, ticked defensively too) -- both are required, confirmed real that leaving either
    unset under-configures the import (see module docstring).
    """
    try:
        await _click_with_consent_retry(page, "Import Gear")
        # :visible, not .last -- confirmed real that this can resolve to two textareas (a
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
    # card updates) -- a short fixed wait matches what was confirmed reliable during manual
    # testing, avoiding a made-up selector for "modal closed" that could break silently.
    await page.wait_for_timeout(2500)


async def _drive_slider_to_max(page: Page, slider_index: int) -> None:
    """Focuses the `slider_index`-th `input[type="range"]` on the page and presses ArrowRight
    repeatedly to drive it to its own max -- NOT `End`, which was confirmed live to move the
    slider only one step regardless of starting position (a site quirk in how QE Live's
    controlled-input re-render fights the browser's native jump-to-max behavior). Safe to call on
    a slider that's already at max: extra ArrowRight presses past the ceiling are no-ops.
    """
    await page.evaluate(
        f"() => document.querySelectorAll('input[type=\"range\"]')[{slider_index}].focus()"
    )
    for _ in range(_SLIDER_MAX_ARROW_PRESSES):
        await page.keyboard.press("ArrowRight")
        await page.wait_for_timeout(80)


async def configure_upgrade_finder(page: Page) -> None:
    """Navigates to the Upgrade Finder tile and configures it for the automated run: Mythic+ Key
    Level driven to true max (NOT the default), and Crafted Gear driven to max defensively
    (already the default, and safe to re-drive since a range slider just clamps at its ceiling).

    Heroic (Max) + Mythic (Max) raid difficulty, Playstyle, and the Secondaries (crafted stat)
    dropdown are deliberately left untouched, NOT clicked defensively -- confirmed real (across
    two different real healer characters) that Heroic (Max)/Mythic (Max) are already the default
    difficulty selection, and these render as toggle buttons in a "select up to two" group rather
    than a one-way selection, so a defensive click on an already-active one would risk deselecting
    it instead of reinforcing it. Playstyle/Secondaries were confirmed to already default to a
    sensible per-spec value too.
    """
    try:
        await _click_with_consent_retry(page, "Upgrade Finder")
        await page.wait_for_timeout(1500)
        await _dismiss_cookie_consent(page)

        await _drive_slider_to_max(page, slider_index=0)  # Mythic+ Key Level
        await _drive_slider_to_max(page, slider_index=1)  # Crafted Gear
    except PlaywrightTimeoutError as exc:
        raise QeSimFailedError(f"Could not configure Upgrade Finder: {exc}") from exc


async def submit_and_capture_result(page: Page) -> dict:
    """Clicks "GO!" and returns the parsed JSON body of the `addUpgradeReport.php` POST it
    triggers -- QE Live's own telemetry upload of the full computed result, captured via a
    request listener registered before the click since it's an outgoing request, not a
    fetchable response (see module docstring).
    """
    loop = asyncio.get_running_loop()
    result_future: asyncio.Future[dict] = loop.create_future()

    def on_request(request):
        if _UPGRADE_REPORT_URL_FRAGMENT in request.url and not result_future.done():
            try:
                payload = json.loads(request.post_data or "{}")
            except json.JSONDecodeError as exc:
                result_future.set_exception(
                    QeSimFailedError(f"Could not parse QE Live's result payload: {exc}")
                )
                return
            result_future.set_result(payload)

    page.on("request", on_request)
    try:
        await _click_with_consent_retry(page, "Go!", force=True)
        return await asyncio.wait_for(
            result_future, timeout=RESULT_CAPTURE_TIMEOUT_MS / 1000
        )
    except (PlaywrightTimeoutError, TimeoutError) as exc:
        raise QeSimFailedError(
            f"QE Live never produced a result within {RESULT_CAPTURE_TIMEOUT_MS // 1000}s."
        ) from exc
    finally:
        page.remove_listener("request", on_request)
