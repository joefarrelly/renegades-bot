"""/admin/ -- super-admin only, and always gated on the *real* logged-in identity
(`require_real_super_admin` in web/deps.py) rather than any active impersonation, so it stays
reachable to exit a simulation.

Officer emails
--------------
Add/remove officer emails. The `SUPER_ADMIN_EMAIL` account always has access regardless of this
list.

View As
-------
Pick any configured officer to browse the site as them: `POST /admin/impersonate` sets
`session["impersonate_email"]`, and `web/deps.py:get_effective_user` is what
`require_officer`/`require_super_admin` actually check against, so pages render exactly as that
officer would see them -- used to verify officer-level permission gating without needing a second
Google account. A persistent banner (base.html, reading `request.session` directly rather than the
effective user, since the whole point is it must render even when the simulated user isn't a super
admin) offers "Exit simulation" (`POST /admin/stop-impersonating`) from any page.

Feature toggles
---------------
The Nightly Sync card's Feature Toggles subsection lists runtime on/off switches for things not
worth an env var and a redeploy, each backed by a boolean column on `AppSetting` (a single-row
`id=1` table) and flipped through one shared route (`POST /admin/settings/toggle/{flag_name}`,
checked against a `TOGGLEABLE_FLAGS` allowlist rather than trusting an arbitrary attribute name),
so adding a new toggle only needs a new column, migration and template row rather than a new
route. `logs_import_enabled` hides/shows /logs/'s manual "Import report" form (the `POST
/logs/import` route itself checks the same flag and 404s if off, so a stale tab with the form still
visible can't bypass it), and `raid_bis_ingest_enabled` hides/shows the "Add a sim" paste form on
/raid/'s BIS tab (the automated Droptimizer/QE Live runs' own `_ingest_droptimizer`/
`_ingest_qe_report` calls are unaffected either way, since they call those functions directly
rather than the HTTP route). Raid/boss creation in /settings/ has no toggle: Blizzard-journal
import was removed entirely rather than hidden behind a flag.

Sync buttons
------------
One button per sync step (`POST /admin/sync/checks`, `/gear`, `/talents`, `/boss-phases`,
`/discord-tags`, `/reanalyze`) rather than a single "run everything" button, split deliberately so
that e.g. syncing gear before a Droptimizer run doesn't also kick off a fight reanalyze.

`/admin/sync/checks` is the one exception that isn't a single step: it calls
`bot/cogs/sync_vault.py:run_checks_sync()` (Kills, Mounts, Vault and Gear together, same as
their shared 2-hour background loop) rather than separate buttons, since /checks/'s "Last synced"
indicator (`AppSetting.checks_synced_at`) only reflects a full successful run of all of them
together -- a button running just one of them wouldn't update it and would be misleading.
`/admin/sync/gear` stays as a quicker gear-only refresh (e.g. right before a Droptimizer run),
but doesn't stamp that indicator.

`/admin/sync/talents`/`/boss-phases`/`/discord-tags`/`/reanalyze` remain on the nightly
1am UTC loop (`bot/cogs/sync_kills.py:run_nightly_sync()`), while kills/mounts/vault/gear run
together every 2 hours on the clock (`SyncVault.sync_loop`, fixed slots at
00:00/02:00/.../22:00 UTC via `tasks.loop(time=SYNC_TIMES)` rather than a rolling `hours=2`
interval, so restarts don't drift the schedule). `/admin/sync/gear` is the web-request equivalent of
`bot/cogs/sync_kills.py:sync_gear()`. `/admin/sync/discord-tags` refreshes `Raider.discord_tag`,
normally the separate 1:10am UTC loop in `bot/cogs/sync_discord_tags.py`, run here via
`web/discord_client.py:fetch_all_guild_member_tags` (a paginated `GET /guilds/{id}/members` REST
call) instead of that loop's gateway member cache, since the web process has no gateway
connection. `/admin/sync/reanalyze` spawns the same background subprocess as everything else that
triggers a reanalyze, since `reanalyze_fights()` is CPU-bound with no `await` in its per-fight
loop and would otherwise block the web server for the whole pass.

Droptimizer automation (experimental, gated by DROPTIMIZER_AUTOMATION_ENABLED)
-----------------------------------------------------------------------------
"Run Droptimizer now" drives a headless Playwright browser (`bot/raidbots_automation.py`, with a
realistic desktop Chrome UA/viewport rather than Playwright's default headless fingerprint)
through Raidbots' Droptimizer form, submitting every job in
`bot.raidbots_automation.ALL_JOBS` for every active, Discord-linked raider and pasting a SimC
profile generated from each raider's own data (`scripts/run_raidbots_sims.py:_raider_simc_text`,
sourced from `RaiderCurrentGear`/`Raider.race`/`Raider.level`) rather than looking the character up
on Raidbots' own armory integration. Each finished report is ingested through the same
`web/routers/raid.py:_ingest_droptimizer` path a manually pasted report uses.

Before a raider's job batch is submitted, the script also does its own live Blizzard armory
re-fetch right then (`_refresh_raider_gear`, once per raider not per job), so a sim never runs
against gear that's gone stale between the last 2-hourly sync and whenever the run actually
happens; a failed live refresh is logged and falls back to the last-synced data rather than
aborting that raider's batch.

Healers are excluded from the roster before it's even built (`_active_dps_raiders`/`_is_dps_raider`,
checked against `Raider.sim_spec` + `wow_class` via `f"{spec} {wow_class}"` in
`bot/raidbots_automation.py:NON_DPS_SPEC_NAMES`, the 7 healer specs -- rather than the coarse,
manually-set `Raider.role`, which can go stale in exactly the way `sim_spec` doesn't), so a healer,
or a raider with no `sim_spec` set at all, never shows up in this page's run summary or the "Test a
single raider" dropdown at all, rather than being included and then generating a
`NonDpsSpecError`/`MissingSimSpecError` skip per job (previously the case, and noisy at ~20 rows
per excluded raider). Augmentation Evoker is deliberately NOT excluded despite its near-zero
personal damage making a single-target Patchwerk dps number close to meaningless for it: unlike a
healer spec it has nowhere else to go (the QE Live automation below only covers the 7 healer
specs), so it's still simmed via Raidbots rather than disappearing from gearing coverage entirely.
A raider whose `(wow_class, sim_spec)` has no `SimcTalentPreset` is also skipped
(`MissingTalentPresetError`) rather than falling back to a blank talents line -- deliberately no
soft fallback, since a fully automated run with no talents selected would queue a real, silently
wrong Droptimizer sim rather than fail loudly. All of these reasons are independent of which job is
being submitted, so `_partition_simmable_raiders` checks them once per raider (`_raider_precheck`)
before any browser page opens, recording a benign skip for every one of that raider's jobs up front
instead of paying the per-submission stagger job by job only to rediscover the same skip each time.

`bot/raidbots_automation.py:DroptimizerJob` generalizes "what to sim": `RAID_MYTHIC_JOB`/
`RAID_HEROIC_JOB` (Patchwerk, 1 Boss, 5 minutes, gear upgraded to the max available track, picked
via the "Season N Raids" source's own Raid Difficulty tile grid); `PROFESSION_JOB` (Epic
Profession Items at its highest item-level tile); and `MPLUS_JOBS` (each of the 8 current-season
dungeons individually, since Raidbots' combined "All Dungeons" option requires Premium, at its
`+10 Vault` Great Vault tile). `ALL_JOBS` is all of these combined (11 total).

A separate "Test a single raider" form (`POST /admin/run-raidbots-sims-test`, raider picked from a
dropdown of active raiders) runs `ALL_JOBS` against just one raider, for verifying new job types
before wiring them into the real all-raiders button.

`NoDroptimizerCandidatesError` (a `SimFailedError` subclass) is raised when Raidbots' own
"something weird happened" banner appears instead of queuing a run: confirmed real this means the
source/dungeon selection had no upgrade candidates to offer (the raider's current gear is already
best-in-slot from that source), not a genuine automation failure, so it's raced against the normal
queue-confirm redirect (via `asyncio.wait`) and logged/displayed at a lower severity than a real
failure.

All these routes share a `DroptimizerSimRun` row (created by the route, updated by
`scripts/run_raidbots_sims.py` as a background subprocess, same `asyncio.create_subprocess_exec`
pattern as fight reanalysis) that this page both renders on load and polls live every 5s
(`GET /admin/raidbots-sim-status`, same pattern as /logs/'s pull-tracking poll) while a run is in
progress, grouped by raider in the UI (`DroptimizerSimRun.pending`/`.results` store `raider`/`job`
as separate fields, not a combined string, specifically so this page can group multi-job output by
raider instead of one long flat list). Per-subject rows (`_sim_run_subjects`, shared by the initial
render and the live poll) are a collapsible `<details>` per raider rather than a flat summary line,
class-colored via a `Raider.character_name -> wow_class` lookup (`_raider_classes`) the same way
every other roster listing in the app is, with a "Gear synced"/"Gear stale" badge next to the name
(omitted entirely if that raider never reached the live-refresh step, e.g. an upfront-skipped
raider) and, once expanded, every one of that raider's jobs with its own status/error.

The script submits one raider/profile's jobs at a time: every job for the current subject is
submitted back-to-back with a randomized 5-15s stagger between submissions, then it waits for all
of that subject's reports to finish (or time out) before moving on -- deliberately serial across
raiders rather than dozens interleaved in flight at once, so a run looks like one person working
through Raidbots for one character before starting the next. Within a subject's own jobs it polls
every pending report's own `data.json` independently until each is ready: Raidbots redirects to the
report URL as soon as a run is merely *queued*, well before it's finished, so the poll checks the
report data itself rather than trusting that redirect (that redirect wait also has its own longer
`QUEUE_CONFIRM_TIMEOUT_MS`, since it alone gets measurably slower once many other sims are already
queued/running). A second button-triggered run is refused while one is in progress, purely so two
invocations of the script can't race and double-submit the same raiders.

Confirmed real that Raidbots auto-restores the previously-submitted profile and its already-chosen
source/difficulty/upgrade-level from browser storage whenever the same page/context revisits the
blank Droptimizer URL (as this script's one-page-per-run design does for every job after the
first), rather than showing a genuinely blank form: `submit_paste_job`'s editor click uses
`force=True` and a `Ctrl+A` select-all before inserting (the restored page's leftover item-icon grid
otherwise intercepts the click point, and a non-empty editor would just get the new text inserted at
the old cursor position instead of replacing it), and `_select_source_and_configure`'s three tile
clicks (source/dungeon/level) also use `force=True` and `.first` on the level tile, since a bare
item-level number like "331" also appears throughout the restored page's leftover item-candidate
list.

`scripts/run_raidbots_sims.py`'s `main()` takes an optional `(mode, target)` pair
(`"raider"`/`"job"`/`"retry"`, or `None` for the default all-raiders flow) selecting which flow to
run. `"job"` (target a `DroptimizerJob.key`) runs just that one job against every
active/Discord-linked raider, dispatching through a `WorkItem` list (`label`, `job_key`, and a
`submit` closure over the `Raider` that item is for) grouped by `label` (`itertools.groupby`,
relying on `_raider_work_items` already yielding items grouped by raider) so the
submit-all-of-this-raider's-jobs-then-wait loop needs no special-casing. `retry <source_run_id>`
(`_retry_work_items`) re-submits only the `(raider, job)` pairs that failed (`results[].ok is
False` and not `benign`) on a previous run, instead of re-running that run's every raider's full
`ALL_JOBS` just to retry a handful of flaky jobs; `raider` is looked up by `character_name`. It's
triggered by this page's "Retry N failed jobs" button (`POST
/admin/run-raidbots-sims-retry-failed`, shown once a run has finished and has failures), sharing
the same tracking/subprocess/one-run-at-a-time guard as the other routes.

Since 2026-08 the full all-raiders batch also runs automatically
(`bot/cogs/sync_droptimizer_sims.py`) at 5am UTC on Monday/Wednesday/Thursday, the mornings after
each raid night, sharing `bot/raidbots_run_control.py`'s
`reserve_raidbots_run`/`spawn_raidbots_sim_subprocess` with the button routes so a scheduled run
and a button-triggered one can't race each other; the button stays for ad-hoc re-runs. Every job
checks `DroptimizerJobGearSnapshot` before opening a browser page and skips (`GearUnchangedError`,
benign) a raider whose gear signature for that specific job hasn't changed since it last
successfully simmed, so a scheduled run on a quiet week mostly no-ops instead of resimming the
whole roster.

"Purge all sims" (`POST /admin/purge-sims`, confirm-gated) deletes every `DroptimizerSim` row: the
season-transition step for /raid/'s BIS/Boss Loot tabs, since `DroptimizerSim` has no season column
and stale prior-season M+/individually-tiled-raid sims have nothing that overwrites them on their
own. `RaiderCurrentGear` is untouched; officers re-run Droptimizer sims for the roster afterward.

See `bot/raidbots_automation.py`'s module docstring for the full file list to delete if this
experiment needs to be pulled.

QE Live automation (experimental, gated by QE_AUTOMATION_ENABLED)
-----------------------------------------------------------------
"Run QE Live upgrade finder now" is the healer equivalent, driving `bot/qe_automation.py` +
`scripts/run_qe_upgrade_finder.py` against questionablyepic.com/live's Upgrade Finder instead of
Raidbots' Droptimizer. Substantially simpler than the Droptimizer flow: QE Live has no talent
system and no job matrix in the Raidbots sense (Dungeon/Crafted/Delves upgrades all come back in
one synchronous result, captured via a Playwright request listener on the `addUpgradeReport.php`
POST QE Live's own UI fires, not a queued/polled report) -- but it does need 2 such results per
raider, not 1: `bot.qe_automation.RAID_DIFFICULTIES` ("Mythic" then "Heroic"), since QE Live's own
Raid Difficulty picker is confirmed single-select (a stale earlier assumption here had it covering
both at once). Only supports the 7 healer specs (`bot/qe_automation.py:HEALER_SPEC_TILES`), so the
roster is pre-filtered to just those before a run starts, mirroring the DPS side's own healer
exclusion.

It shares the same `QeUpgradeFinderRun` tracking, `/admin/qe-run-status` poll, `QeGearSnapshot`
unchanged-gear skip, and scheduled cog (`bot/cogs/sync_qe_upgrade_finder.py`, 5:30am UTC
Mon/Wed/Thu -- offset 30 minutes after the Droptimizer run so the two headless-Chromium automations
don't compete for the VPS's limited RAM at the same instant) shape as the Droptimizer flow, via its
own independent `bot/qe_run_control.py` guard.

wowaudit wishlist upload (experimental)
----------------------------------------
"Upload to wowaudit" pushes each raider's latest Heroic/Mythic raid report (a DPS raider's
`DroptimizerSim` with `source="raid"`, or a healer's `QeUpgradeFinderSim.mythic_report_id`/
`heroic_report_id`) to wowaudit's own per-character wishlist via `POST /v1/wishlists`
(`web/wowaudit_client.py:upload_wishlist_report`, confirmed by wowaudit to accept a QE Live
report id the same way as a Raidbots one). Mythic and Heroic each upload under their own
`configuration_name` ("Mythic"/"Heroic"): confirmed live wowaudit genuinely keeps each
difficulty's computed item/percentage data separate even though it's driven from the same
uploaded report per spec (see WowauditWishlistUpload's docstring) -- pushed Heroic-then-Mythic
(`_raider_wowaudit_reports`'s own fixed order), specifically so Mythic (the more complete/
authoritative difficulty, and the only one still being simmed once a season is Mythic-only) is
whichever report wowaudit's own `report_id`/`report_uploaded_at` fields end up reflecting.

A plain synchronous route, not a background subprocess like the Droptimizer/QE Live automations
above: unlike those, this makes no headless-browser calls, just a handful of small HTTP POSTs, so
there's nothing to poll/track and no `*Run` row for it. `character_id` is `Raider.wowaudit_id`
(wowaudit's own numeric character id, stamped during `raid.py:_sync_roster`, distinct from this
app's own `Raider.id`): a raider with no `wowaudit_id` (never seen by a roster sync since that
column was added) is skipped outright, and a raider with neither a raid `DroptimizerSim` nor a
QE Live report on file has nothing to upload either.

"Upload raider" (`POST /admin/upload-wowaudit-wishlists-test`) scopes the same logic to one raider,
for verifying the upload works before using the all-raiders button; unlike the two triggers below,
it calls `_upload_raider_wishlists` directly rather than `run_wowaudit_wishlist_upload`, so it
does NOT get its own `WowauditUploadRun` log row -- it's a one-off verification action, not a real
roster push.

Every real run (`run_wowaudit_wishlist_upload`, both the button and the scheduled post-sim push)
persists a `WowauditUploadRun` row (`shared/models.py`) with a `{raider, config, status, error,
report_id}` entry per raider considered -- `status` one of "uploaded"/"preserved"/"failed"/
"skipped", `config`/`report_id` `None` for a raider skipped before any upload was attempted (no
`wowaudit_id` linked, or no raid report on file). `/admin/`'s wowaudit Upload tab reads the most
recent row (`_wowaudit_run_subjects` groups its flat results by raider) to show exactly what got
uploaded, what was preserved, what failed, and what was skipped and why -- the detail
`run_wowaudit_wishlist_upload`'s own aggregate-counts return value never carried.

Before overwriting, each raider (not each difficulty -- see WowauditWishlistUpload's docstring for
why wowaudit's own live state can't distinguish Mythic from Heroic once uploaded) is checked
against wowaudit's own live state (`GET /v1/wishlists`, `web/wowaudit_client.py:fetch_wishlists`,
fetched once per run since that endpoint has no per-character filter) so a raider's own
more-recent manual wishlist upload isn't silently clobbered: see `_wowaudit_upload_decision` for
the full comparison and `AppSetting.wowaudit_wishlist_preserve_days` for the officer-editable
freshness window. A raider with no `Raider.sim_spec` set skips this check entirely and always
uploads, since wowaudit's wishlist state is keyed per spec and there's nothing to look up without
one.

Confirmed live (2026-08-18) both halves of this now work end-to-end -- a report uploaded either
way shows up in wowaudit's own UI. The Droptimizer (DPS) half initially always failed with
`{"created": false, "base": ["Report character doesn't match"]}` (see
web/wowaudit_client.py:WishlistUploadRejectedError): tracked down to shared/simc_profile.py
generating an invalid `server=` value (Blizzard's own REST-API realm slug, hyphenated, e.g.
"shattered-hand") where SimC's real addon-export convention is underscore-separated instead
("shattered_hand") -- confirmed against a real in-game SimC-addon export. Raidbots silently
accepted the hyphenated value with no error banner, but the resulting report never resolved a
real realm/guild identity, which is what wowaudit's own character-matching then rejected on. A
second, independent bug in the same generated text (multi-word class names using
simc_slug()'s general underscore convention, e.g. `demon_hunter=`, instead of SimC's actual
no-separator class token `demonhunter=`) went further and made Raidbots fail to parse the profile
at all ("No character loaded", no tiles ever render) for Demon Hunter/Death Knight raiders
specifically -- unrelated to wowaudit, but found via the same investigation. Both are now fixed
in shared/simc_profile.py:build_simc_text/_simc_class_token.
"""

import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.cogs.sync_kills import sync_gear
from bot.cogs.sync_vault import run_checks_sync
from bot.qe_automation import HEALER_SPEC_TILES
from bot.qe_run_control import reserve_qe_run, spawn_qe_sim_subprocess
from bot.raidbots_automation import NON_DPS_SPEC_NAMES
from bot.raidbots_run_control import reserve_raidbots_run, spawn_raidbots_sim_subprocess
from bot.wcl_phases import sync_boss_example_phases
from bot.wcl_reanalyze import spawn_reanalyze_subprocess
from bot.wcl_talents import sync_talent_nodes
from shared.app_settings import get_app_settings
from shared.models import (
    DroptimizerJobGearSnapshot,
    DroptimizerSim,
    DroptimizerSimRun,
    OfficerEmail,
    QeGearSnapshot,
    QeUpgradeFinderRun,
    QeUpgradeFinderSim,
    Raider,
    WarcraftLogsReport,
    WowauditUploadRun,
    WowauditWishlistUpload,
)
from web.config import settings
from web.deps import get_session, require_real_super_admin
from web.discord_client import fetch_all_guild_member_tags
from web.wowaudit_client import (
    WishlistUploadRejectedError,
    fetch_wishlists,
    upload_wishlist_report,
)

router = APIRouter(prefix="/admin", dependencies=[Depends(require_real_super_admin)])
templates = Jinja2Templates(directory="web/templates")
log = logging.getLogger(__name__)

REANALYZE_REPORT_CHOICES = 40


def _ok(url: str, msg: str) -> str:
    return f"{url}?msg={quote(msg)}&type=success"


@router.get("/", response_class=HTMLResponse)
async def admin_index(
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> HTMLResponse:
    officers = list(
        await session.scalars(select(OfficerEmail).order_by(OfficerEmail.email))
    )
    latest_sim_run = await session.scalar(
        select(DroptimizerSimRun).order_by(DroptimizerSimRun.id.desc()).limit(1)
    )
    active_raiders = list(
        await session.scalars(
            select(Raider)
            .where(Raider.is_active.is_(True))
            .order_by(Raider.character_name)
        )
    )
    # Filtered to real Droptimizer candidates (mirrors scripts/run_raidbots_sims.py:
    # _is_dps_raider) so a healer never even appears as a pickable option here: picking one via
    # this dropdown used to succeed (submitting a spec Raidbots can technically sim but that we
    # don't want DPS-simmed by policy) and only failed with a NonDpsSpecError after the fact.
    droptimizer_test_raiders = [
        raider
        for raider in active_raiders
        if raider.sim_spec is not None
        and f"{raider.sim_spec} {raider.wow_class}" not in NON_DPS_SPEC_NAMES
    ]
    sim_run_subjects = _sim_run_subjects(latest_sim_run) if latest_sim_run else []

    latest_qe_run = await session.scalar(
        select(QeUpgradeFinderRun).order_by(QeUpgradeFinderRun.id.desc()).limit(1)
    )
    qe_test_raiders = [
        raider
        for raider in active_raiders
        if (raider.wow_class, raider.sim_spec) in HEALER_SPEC_TILES
    ]
    qe_run_subjects = _qe_run_subjects(latest_qe_run) if latest_qe_run else []

    wowaudit_upload_test_raiders = [
        raider for raider in active_raiders if raider.wowaudit_id is not None
    ]

    latest_wowaudit_run = await session.scalar(
        select(WowauditUploadRun).order_by(WowauditUploadRun.id.desc()).limit(1)
    )

    reanalyze_reports = list(
        await session.scalars(
            select(WarcraftLogsReport)
            .where(
                WarcraftLogsReport.ignored.is_(False), WarcraftLogsReport.fights.any()
            )
            .order_by(WarcraftLogsReport.start_time.desc())
            .limit(REANALYZE_REPORT_CHOICES)
        )
    )

    app_settings = await get_app_settings(session)
    return templates.TemplateResponse(
        request,
        "admin/index.html",
        {
            "user": user,
            "officers": officers,
            "super_admin_email": settings.super_admin_email.lower(),
            "droptimizer_automation_enabled": settings.droptimizer_automation_enabled,
            "latest_sim_run": latest_sim_run,
            "sim_run_subjects": sim_run_subjects,
            "raider_classes": await _raider_classes(
                session,
                [s["name"] for s in sim_run_subjects]
                + [s["name"] for s in qe_run_subjects]
                + (
                    [entry["raider"] for entry in latest_wowaudit_run.results]
                    if latest_wowaudit_run
                    else []
                ),
            ),
            "droptimizer_test_raiders": droptimizer_test_raiders,
            "qe_automation_enabled": settings.qe_automation_enabled,
            "latest_qe_run": latest_qe_run,
            "qe_run_subjects": qe_run_subjects,
            "qe_test_raiders": qe_test_raiders,
            "wowaudit_upload_test_raiders": wowaudit_upload_test_raiders,
            "latest_wowaudit_run": latest_wowaudit_run,
            "wowaudit_run_subjects": _wowaudit_run_subjects(latest_wowaudit_run)
            if latest_wowaudit_run
            else [],
            "wowaudit_wishlist_preserve_days": app_settings.wowaudit_wishlist_preserve_days,
            "reanalyze_reports": reanalyze_reports,
            "logs_import_enabled": app_settings.logs_import_enabled,
            "raid_bis_ingest_enabled": app_settings.raid_bis_ingest_enabled,
            "survey_responses_enabled": app_settings.survey_responses_enabled,
            "sim_automation_enabled": app_settings.sim_automation_enabled,
            "wowaudit_auto_upload_enabled": app_settings.wowaudit_auto_upload_enabled,
        },
    )


# Every AppSetting boolean flag that /admin/'s Feature Toggles list is allowed to flip via
# toggle_app_setting below. Checked against this rather than trusting `flag_name` as an
# arbitrary attribute name, since it's passed straight to setattr.
TOGGLEABLE_FLAGS = {
    "logs_import_enabled",
    "raid_bis_ingest_enabled",
    "survey_responses_enabled",
    "sim_automation_enabled",
    "wowaudit_auto_upload_enabled",
}


@router.post("/settings/toggle/{flag_name}")
async def toggle_app_setting(
    flag_name: str,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse:
    """Flips one AppSetting boolean flag by name (see shared/models.py:AppSetting for what each
    one controls). Shared by every row in /admin/'s Feature Toggles list, so adding a new toggle
    there only needs a new AppSetting column, migration, and template row, not a new route.
    """
    if flag_name not in TOGGLEABLE_FLAGS:
        raise HTTPException(status_code=404, detail="Not found")
    app_settings = await get_app_settings(session)
    setattr(app_settings, flag_name, not getattr(app_settings, flag_name))
    await session.commit()
    return RedirectResponse("/admin/", status_code=303)


@router.post("/settings/wowaudit-wishlist-preserve-days")
async def update_wowaudit_wishlist_preserve_days(
    wowaudit_wishlist_preserve_days: int = Form(...),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse:
    """Sets AppSetting.wowaudit_wishlist_preserve_days, the freshness window the "Upload to
    wowaudit" button's preserve check uses (see WowauditWishlistUpload's docstring). Bounded to a
    sane range rather than trusting arbitrary input, same rationale as
    settings.py:update_vault_mplus_slots_required's own bound.
    """
    if not 0 <= wowaudit_wishlist_preserve_days <= 90:
        raise HTTPException(status_code=400, detail="Must be between 0 and 90 days")
    app_settings = await get_app_settings(session)
    app_settings.wowaudit_wishlist_preserve_days = wowaudit_wishlist_preserve_days
    await session.commit()
    return RedirectResponse("/admin/", status_code=303)


@router.post("/officers/add")
async def add_officer(
    email: str = Form(...),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse:
    email = email.strip().lower()
    existing = await session.scalar(
        select(OfficerEmail).where(OfficerEmail.email == email)
    )
    if existing is None:
        session.add(OfficerEmail(email=email, added_at=datetime.utcnow()))
        await session.commit()
    return RedirectResponse("/admin/", status_code=303)


@router.post("/officers/remove/{officer_id}")
async def remove_officer(
    officer_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse:
    officer = await session.get(OfficerEmail, officer_id)
    if officer is None:
        raise HTTPException(status_code=404, detail="Not found")
    await session.delete(officer)
    await session.commit()
    return RedirectResponse("/admin/", status_code=303)


@router.post("/impersonate")
async def start_impersonation(
    request: Request,
    email: str = Form(...),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse:
    """Simulates browsing the site as another officer, so the super admin can verify what a
    non-super-admin officer can and can't access (e.g. the /logs/ and Setup Logs tab gating).
    Not a plain data-fetch form: a full redirect to / is needed so the header/nav re-renders
    under the new effective identity.
    """
    email = email.strip().lower()
    officer = await session.scalar(
        select(OfficerEmail).where(OfficerEmail.email == email)
    )
    if officer is None:
        raise HTTPException(status_code=404, detail="Not an officer")
    request.session["impersonate_email"] = officer.email
    return RedirectResponse("/", status_code=303)


@router.post("/stop-impersonating")
async def stop_impersonation(
    request: Request,
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse:
    request.session.pop("impersonate_email", None)
    return RedirectResponse("/admin/", status_code=303)


@router.post("/sync/checks")
async def sync_checks_now(
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse:
    """Runs Kills, Mounts, Vault, and Gear together on demand instead of waiting for their
    shared 2-hour loop (bot/cogs/sync_vault.py:run_checks_sync()): kept as one combined button,
    not separate ones, since /checks/'s "Last synced" indicator (AppSetting.checks_synced_at)
    only reflects a full, successful run of all of them together; a button that ran just one of
    them wouldn't update it and would be misleading.
    """
    await run_checks_sync()
    return RedirectResponse(
        _ok("/admin/", "Checks sync (kills, mounts, vault, gear) complete."),
        status_code=303,
    )


@router.post("/sync/gear")
async def sync_gear_now(
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse:
    """Refreshes RaiderCurrentGear (and race/level) for every active raider: the same step the
    scheduled 2-hour checks loop runs (bot.cogs.sync_vault.run_checks_sync), on demand rather
    than
    waiting for the next cycle, e.g. right before running Droptimizer sims for the roster.
    """
    checked, touched = await sync_gear()
    log.info("Gear sync: %d raiders checked, %d items touched", checked, touched)
    return RedirectResponse(
        _ok(
            "/admin/", f"Gear sync: {checked} raiders checked, {touched} items touched."
        ),
        status_code=303,
    )


@router.post("/sync/talents")
async def sync_talents_now(
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse:
    node_count, cooldown_count = await sync_talent_nodes()
    log.info("Talent node sync: %d nodes, %d cooldowns", node_count, cooldown_count)
    return RedirectResponse(
        _ok(
            "/admin/",
            f"Talent node sync: {node_count} nodes, {cooldown_count} cooldowns.",
        ),
        status_code=303,
    )


@router.post("/sync/boss-phases")
async def sync_boss_phases_now(
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse:
    checked, updated = await sync_boss_example_phases()
    log.info("Boss phase cache: %d bosses checked, %d updated", checked, updated)
    return RedirectResponse(
        _ok(
            "/admin/", f"Boss phase cache: {checked} bosses checked, {updated} updated."
        ),
        status_code=303,
    )


@router.post("/sync/discord-tags")
async def sync_discord_tags_now(
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse:
    """Refreshes Raider.discord_tag, normally the separate 1:10am UTC loop in
    bot/cogs/sync_discord_tags.py: run here via REST (fetch_all_guild_member_tags) instead
    of that loop's gateway member cache, since the web process has no gateway connection.
    """
    async with httpx.AsyncClient(timeout=15) as client:
        member_tags = await fetch_all_guild_member_tags(client)
    raiders = list(
        await session.scalars(select(Raider).where(Raider.discord_id.is_not(None)))
    )
    updated = 0
    for raider in raiders:
        tag = member_tags.get(raider.discord_id)
        if tag is not None and raider.discord_tag != tag:
            raider.discord_tag = tag
            updated += 1
    await session.commit()
    log.info("Discord tag sync: %d raiders checked, %d updated", len(raiders), updated)
    return RedirectResponse(
        _ok(
            "/admin/",
            f"Discord tag sync: {len(raiders)} raiders checked, {updated} updated.",
        ),
        status_code=303,
    )


@router.post("/sync/reanalyze")
async def reanalyze_fights_now(
    background_tasks: BackgroundTasks,
    report_id: str = Form(""),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse:
    """Spawns fight reanalysis as a subprocess rather than calling reanalyze_fights()
    in-process, since that step is CPU-bound with no `await` in its per-fight loop and would
    otherwise block the web server for the whole pass.

    `report_id` (the page's dropdown, blank = "All reports"; a str since FastAPI 422s a blank
    value for an `int | None` form field) scopes it to one report, for
    checking an analysis change against one raid night without waiting on the whole history.
    Progress and the final count go to the web container's logs (see
    spawn_reanalyze_subprocess), not back to this page.
    """
    if not report_id:
        background_tasks.add_task(spawn_reanalyze_subprocess)
        scope = "all reports"
    else:
        report = (
            await session.get(WarcraftLogsReport, int(report_id))
            if report_id.lstrip("-").isdigit()
            else None
        )
        if report is None:
            raise HTTPException(
                status_code=404, detail=f"No report with id {report_id!r}"
            )
        background_tasks.add_task(spawn_reanalyze_subprocess, report_id=report.id)
        scope = report.title
    return RedirectResponse(
        _ok("/admin/", f"Fight reanalysis ({scope}) started in the background."),
        status_code=303,
    )


@router.post("/purge-sims", response_model=None)
async def purge_all_sims(
    fragment: bool = Form(False),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse | JSONResponse:
    """Deletes every ingested DroptimizerSim, for a clean start at the beginning of a new season.

    DroptimizerSim has no season column: a combined-tile raid sim (raid_instance_id is Raidbots'
    own negative sentinel for that season's tile, see DroptimizerSim's docstring)
    naturally gets replaced as officers re-sim into the next season's tile, but M+ dungeon sims
    (dungeon rotation changes every season) and individually-tiled raid sims don't have anything
    that overwrites them, so they'd otherwise linger as stale prior-season data forever. Wiping
    the table and re-running Droptimizer sims for the roster is simpler than retrofitting season
    scoping onto a model that was deliberately built without it (see DroptimizerSim's docstring).
    RaiderCurrentGear (the 2-hourly Blizzard armory sync) is untouched, so the BIS/Boss Loot tabs
    just show no sim data until the roster is re-simmed.

    Also wipes `DroptimizerSimRun` (every past run's tracking row, including the one the
    "Last run: N succeeded" status box on this page reads) and `DroptimizerJobGearSnapshot`
    (the per-raider/job "gear unchanged since last sim" cache): confirmed real that leaving
    either behind after a purge is actively misleading/broken, not just stale -- the status box
    would keep showing a since-deleted run's results, and every raider whose gear genuinely
    hasn't changed would immediately skip via `GearUnchangedError` on the very next run despite
    the sim data it was guarding having just been wiped, since that check only compares gear
    signatures and has no idea the underlying DroptimizerSim it was protecting is gone.
    """
    sim_result = await session.execute(delete(DroptimizerSim))
    await session.execute(delete(DroptimizerSimRun))
    await session.execute(delete(DroptimizerJobGearSnapshot))
    await session.commit()
    log.info(
        "Purged %d DroptimizerSim rows (+ run history/gear snapshots)",
        sim_result.rowcount,
    )
    msg = f"Purged {sim_result.rowcount} Droptimizer sim(s)."
    if fragment:
        return JSONResponse({"toast": msg, "toast_type": "success"})
    return RedirectResponse(_ok("/admin/", msg), status_code=303)


@router.post("/purge-qe-sims", response_model=None)
async def purge_all_qe_sims(
    fragment: bool = Form(False),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse | JSONResponse:
    """Deletes every ingested QeUpgradeFinderSim, same season-transition rationale as
    purge_all_sims: QeUpgradeFinderSim has no season column either.

    Also wipes `QeUpgradeFinderRun` and `QeGearSnapshot`, same reasoning as purge_all_sims
    wiping their Droptimizer equivalents: a leftover run row leaves a stale "Last run" status
    behind, and a leftover gear snapshot would skip every unchanged healer via
    `QeGearUnchangedError` on the next run despite the sim it was guarding now being gone.
    """
    sim_result = await session.execute(delete(QeUpgradeFinderSim))
    await session.execute(delete(QeUpgradeFinderRun))
    await session.execute(delete(QeGearSnapshot))
    await session.commit()
    log.info(
        "Purged %d QeUpgradeFinderSim rows (+ run history/gear snapshots)",
        sim_result.rowcount,
    )
    msg = f"Purged {sim_result.rowcount} QE Live sim(s)."
    if fragment:
        return JSONResponse({"toast": msg, "toast_type": "success"})
    return RedirectResponse(_ok("/admin/", msg), status_code=303)


def _sim_run_subjects(run: DroptimizerSimRun) -> list[dict]:
    """One row per raider/profile the run has touched so far, in the order each was first seen
    across `results` then `pending`, with counts of ingested/failed/skipped/still-pending jobs,
    the per-job detail behind those counts (`jobs`, for the admin page's per-raider collapsible
    section), and whether the pre-batch live gear refresh succeeded (`gear_ok`: True/False/None,
    None meaning this raider never reached that step at all: see
    scripts/run_raidbots_sims.py:_refresh_raider_gear). Lets the admin page show at a glance
    which subjects are fully done (and how many sims were actually ingested) vs still running,
    since `results`/`pending`/`gear_refresh` alone are just flat per-job/per-raider lists with no
    per-subject rollup. Shared between the index route's initial render and the
    `/raidbots-sim-status` poll target so both use the same grouping.

    A `benign=True` result (see DroptimizerSimRun's docstring) counts toward `skipped`, not
    `failed`: Raidbots genuinely had nothing to sim for that job, not an automation problem.
    """
    order: list[str] = []
    counts: dict[str, dict[str, int]] = {}
    jobs_by_raider: dict[str, list[dict]] = {}

    def _bucket(name: str) -> dict[str, int]:
        if name not in counts:
            order.append(name)
            counts[name] = {"ingested": 0, "failed": 0, "skipped": 0, "pending": 0}
            jobs_by_raider[name] = []
        return counts[name]

    for item in run.results:
        if item["ok"]:
            key = "ingested"
        elif item.get("benign"):
            key = "skipped"
        else:
            key = "failed"
        _bucket(item["raider"])[key] += 1
        jobs_by_raider[item["raider"]].append(
            {"job": item["job"], "status": key, "error": item.get("error")}
        )
    for item in run.pending:
        _bucket(item["raider"])["pending"] += 1
        jobs_by_raider[item["raider"]].append(
            {"job": item["job"], "status": "pending", "error": None}
        )

    # Last entry per raider wins: only relevant for a retried raider, where a later gear
    # refresh attempt supersedes an earlier one from a prior run.
    gear_ok_by_raider = {entry["raider"]: entry["ok"] for entry in run.gear_refresh}

    return [
        {
            "name": name,
            **counts[name],
            "jobs": jobs_by_raider[name],
            "gear_ok": gear_ok_by_raider.get(name),
        }
        for name in order
    ]


async def _raider_classes(session: AsyncSession, names: list[str]) -> dict[str, str]:
    """character_name -> wow_class for `names`, so /admin/'s Droptimizer per-raider rows can be
    class-colored the same way every other roster listing in the app is.
    """
    if not names:
        return {}
    rows = await session.execute(
        select(Raider.character_name, Raider.wow_class).where(
            Raider.character_name.in_(names)
        )
    )
    return dict(rows.all())


async def _start_raidbots_run(
    background_tasks: BackgroundTasks,
    session: AsyncSession,
    mode: str | None,
    target: str | None,
    fragment: bool,
) -> RedirectResponse | JSONResponse:
    """Shared body for the four /admin/ Raidbots sim trigger routes below: refuses to start a
    second *run* while one is already in progress (button-triggered or scheduled, see
    bot/cogs/sync_droptimizer_sims.py), so two invocations of the script can't race each other
    and double-submit the same raiders/profiles, then creates the tracking DroptimizerSimRun row
    and spawns the subprocess in the background. reserve_raidbots_run/spawn_raidbots_sim_subprocess
    (bot/raidbots_run_control.py) are shared with that scheduled cog so both trigger paths behave
    identically.

    `fragment` (see the "Fragment swap" pattern in CLAUDE.md): every caller here only needs a
    toast, not a visual change (the Droptimizer card's own status box is already kept live by its
    own poll loop, see /admin/raidbots-sim-status), so the JSON response carries no `html`/
    `removed` at all -- confirmed real that a full-page swap (the old RedirectResponse-only
    behavior) discarded the *other* card's (QE Live's) client-side state too, e.g. an officer's
    expanded per-raider job breakdown, even though starting a Raidbots run has nothing to do with
    QE Live at all.
    """
    run = await reserve_raidbots_run(session)
    if run is None:
        msg = "A Raidbots sim run is already in progress."
        if fragment:
            return JSONResponse({"toast": msg, "toast_type": "error"})
        return RedirectResponse(f"/admin/?msg={quote(msg)}", status_code=303)

    background_tasks.add_task(spawn_raidbots_sim_subprocess, run.id, mode, target)
    if fragment:
        return JSONResponse(
            {"toast": "Raidbots sim run started.", "toast_type": "success"}
        )
    return RedirectResponse("/admin/", status_code=303)


@router.post("/run-raidbots-sims", response_model=None)
async def run_raidbots_sims_now(
    background_tasks: BackgroundTasks,
    fragment: bool = Form(False),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse | JSONResponse:
    """Experimental: starts every Droptimizer job type (bot/raidbots_automation.py:ALL_JOBS --
    raid Mythic, raid Heroic, Epic Profession Items, and all 8 dungeons' +10 Vault) for every active, Discord-linked, non-healer raider via headless-browser automation
    (bot/raidbots_automation.py, scripts/run_raidbots_sims.py), submitted in capped batches rather
    than one at a time: see that script's module docstring for why (Raidbots runs multiple
    non-premium submissions in parallel, so there's no need to wait out each job's
    several-minutes-long sim before starting the next). Gated by
    settings.droptimizer_automation_enabled as a quick kill switch.
    """
    if not settings.droptimizer_automation_enabled:
        raise HTTPException(status_code=404, detail="Not found")
    return await _start_raidbots_run(background_tasks, session, None, None, fragment)


@router.post("/run-raidbots-sims-test", response_model=None)
async def run_raidbots_sims_test(
    background_tasks: BackgroundTasks,
    raider_id: int = Form(...),
    fragment: bool = Form(False),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse | JSONResponse:
    """Experimental: runs every Droptimizer job type (bot/raidbots_automation.py:ALL_JOBS --
    raid Mythic, raid Heroic, Epic Profession Items, and all 8 dungeons' +10 Vault) against a single named raider, for verifying new job types work before wiring them
    into run_raidbots_sims_now's real all-raiders flow. Shares the same DroptimizerSimRun
    tracking/subprocess/one-run-at-a-time guard as that route.
    """
    if not settings.droptimizer_automation_enabled:
        raise HTTPException(status_code=404, detail="Not found")

    raider = await session.get(Raider, raider_id)
    if raider is None:
        raise HTTPException(status_code=404, detail="Raider not found")

    return await _start_raidbots_run(
        background_tasks, session, "raider", raider.character_name, fragment
    )


@router.post("/run-raidbots-sims-retry-failed", response_model=None)
async def run_raidbots_sims_retry_failed(
    background_tasks: BackgroundTasks,
    source_run_id: int = Form(...),
    fragment: bool = Form(False),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse | JSONResponse:
    """Experimental: re-submits only the (raider/profile, job) pairs that failed on a previous
    Raidbots sim run (see scripts/run_raidbots_sims.py:_retry_work_items), instead of re-running
    that run's every raider's full ALL_JOBS just to retry a handful of flaky jobs. Shares the
    same DroptimizerSimRun tracking/subprocess/one-run-at-a-time guard as run_raidbots_sims_now.
    """
    if not settings.droptimizer_automation_enabled:
        raise HTTPException(status_code=404, detail="Not found")

    return await _start_raidbots_run(
        background_tasks, session, "retry", str(source_run_id), fragment
    )


@router.get("/raidbots-sim-status")
async def raidbots_sim_status(
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> dict:
    """Cheap poll target (same pattern as web/routers/logs.py:latest_pull_id) for the /admin/
    page's Raidbots Droptimizer card, which otherwise only reflected the run state as of the
    last full page load: a run can take many minutes, so without this an officer had to keep
    manually reloading to see progress.
    """
    run = await session.scalar(
        select(DroptimizerSimRun).order_by(DroptimizerSimRun.id.desc()).limit(1)
    )
    if run is None:
        return {"status": None}
    subjects = _sim_run_subjects(run)
    return {
        "run_id": run.id,
        "status": run.status,
        "total": run.total,
        "completed": run.completed,
        "failed": run.failed,
        "skipped": run.skipped,
        "current_raider_name": run.current_raider_name,
        "finished_at": run.finished_at.strftime("%Y-%m-%d %H:%M UTC")
        if run.finished_at
        else None,
        "results": run.results,
        "pending": run.pending,
        "subjects": subjects,
        "raider_classes": await _raider_classes(session, [s["name"] for s in subjects]),
    }


def _qe_run_subjects(run: QeUpgradeFinderRun) -> list[dict]:
    """One row per raider the run has touched so far: mirrors _sim_run_subjects, simpler since
    there's only one "job" per raider here (not a job-key matrix), so each raider contributes at
    most one entry to `run.results` rather than one per job. `gear_ok` mirrors
    _sim_run_subjects' own field (True/False/None, None meaning this raider never reached the
    pre-run live gear refresh at all: see scripts/run_qe_upgrade_finder.py:_refresh_raider_gear).
    """
    gear_ok_by_raider = {entry["raider"]: entry["ok"] for entry in run.gear_refresh}
    subjects = []
    for item in run.results:
        if item["ok"]:
            status = "ingested"
        elif item.get("benign"):
            status = "skipped"
        else:
            status = "failed"
        subjects.append(
            {
                "name": item["raider"],
                "status": status,
                "error": item.get("error"),
                "gear_ok": gear_ok_by_raider.get(item["raider"]),
            }
        )
    return subjects


async def _start_qe_run(
    background_tasks: BackgroundTasks,
    session: AsyncSession,
    mode: str | None,
    target: str | None,
    fragment: bool,
) -> RedirectResponse | JSONResponse:
    """Shared body for the QE Live trigger routes below: mirrors _start_raidbots_run, its own
    independent reserve_qe_run/spawn_qe_sim_subprocess guard (see bot/qe_run_control.py) so a
    Raidbots run in progress never blocks a QE Live run or vice versa. `fragment` mirrors
    _start_raidbots_run's own reasoning: a toast-only JSON response (no `html`/`removed`) so
    triggering a QE Live run doesn't blow away the Raidbots card's own client-side state (or vice
    versa) via an unrelated full-page swap.
    """
    run = await reserve_qe_run(session)
    if run is None:
        msg = "A QE Live upgrade finder run is already in progress."
        if fragment:
            return JSONResponse({"toast": msg, "toast_type": "error"})
        return RedirectResponse(f"/admin/?msg={quote(msg)}", status_code=303)

    background_tasks.add_task(spawn_qe_sim_subprocess, run.id, mode, target)
    if fragment:
        return JSONResponse({"toast": "QE Live run started.", "toast_type": "success"})
    return RedirectResponse("/admin/", status_code=303)


@router.post("/run-qe-upgrade-finder", response_model=None)
async def run_qe_upgrade_finder_now(
    background_tasks: BackgroundTasks,
    fragment: bool = Form(False),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse | JSONResponse:
    """Experimental: runs questionablyepic.com/live's Upgrade Finder for every active,
    Discord-linked healer raider via headless-browser automation (bot/qe_automation.py,
    scripts/run_qe_upgrade_finder.py). Gated by settings.qe_automation_enabled as a quick kill
    switch.
    """
    if not settings.qe_automation_enabled:
        raise HTTPException(status_code=404, detail="Not found")
    return await _start_qe_run(background_tasks, session, None, None, fragment)


@router.post("/run-qe-upgrade-finder-test", response_model=None)
async def run_qe_upgrade_finder_test(
    background_tasks: BackgroundTasks,
    raider_id: int = Form(...),
    fragment: bool = Form(False),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse | JSONResponse:
    """Experimental: runs QE Live's Upgrade Finder against a single named healer raider, for
    verifying the automation works before wiring it into run_qe_upgrade_finder_now's real
    all-healers flow. Shares the same QeUpgradeFinderRun tracking/subprocess/one-run-at-a-time
    guard as that route.
    """
    if not settings.qe_automation_enabled:
        raise HTTPException(status_code=404, detail="Not found")

    raider = await session.get(Raider, raider_id)
    if raider is None:
        raise HTTPException(status_code=404, detail="Raider not found")

    return await _start_qe_run(
        background_tasks, session, "raider", raider.character_name, fragment
    )


@router.post("/run-qe-upgrade-finder-retry-failed", response_model=None)
async def run_qe_upgrade_finder_retry_failed(
    background_tasks: BackgroundTasks,
    source_run_id: int = Form(...),
    fragment: bool = Form(False),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse | JSONResponse:
    """Experimental: re-runs only the raiders that failed non-benignly on a previous QE Live run
    (see scripts/run_qe_upgrade_finder.py:_retry_targets). Shares the same QeUpgradeFinderRun
    tracking/subprocess/one-run-at-a-time guard as run_qe_upgrade_finder_now.
    """
    if not settings.qe_automation_enabled:
        raise HTTPException(status_code=404, detail="Not found")

    return await _start_qe_run(
        background_tasks, session, "retry", str(source_run_id), fragment
    )


@router.get("/qe-run-status")
async def qe_run_status(
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> dict:
    """Cheap poll target mirroring raidbots_sim_status, for the /admin/ page's QE Live Upgrade
    Finder card.
    """
    run = await session.scalar(
        select(QeUpgradeFinderRun).order_by(QeUpgradeFinderRun.id.desc()).limit(1)
    )
    if run is None:
        return {"status": None}
    subjects = _qe_run_subjects(run)
    return {
        "run_id": run.id,
        "status": run.status,
        "total": run.total,
        "completed": run.completed,
        "failed": run.failed,
        "skipped": run.skipped,
        "current_raider_name": run.current_raider_name,
        "finished_at": run.finished_at.strftime("%Y-%m-%d %H:%M UTC")
        if run.finished_at
        else None,
        "results": run.results,
        "subjects": subjects,
        "raider_classes": await _raider_classes(session, [s["name"] for s in subjects]),
    }


def _wowaudit_run_subjects(run: WowauditUploadRun) -> list[dict]:
    """One row per raider `run` touched, in the order first seen, grouping `run.results`'
    flat per-(raider, config) entries (see WowauditUploadRun's docstring) the same way
    _sim_run_subjects groups DroptimizerSimRun.results by raider -- so /admin/'s wowaudit Upload
    Log tab can show a collapsible per-raider row (uploaded/preserved/failed/skipped counts) with
    each config's own detail underneath, instead of one long flat list of up to 2 entries per
    raider.
    """
    order: list[str] = []
    entries_by_raider: dict[str, list[dict]] = {}
    for entry in run.results:
        name = entry["raider"]
        if name not in entries_by_raider:
            order.append(name)
            entries_by_raider[name] = []
        entries_by_raider[name].append(entry)

    subjects = []
    for name in order:
        entries = entries_by_raider[name]
        counts = {"uploaded": 0, "preserved": 0, "failed": 0, "skipped": 0}
        for entry in entries:
            counts[entry["status"]] += 1
        subjects.append({"name": name, "entries": entries, **counts})
    return subjects


# Raid difficulty (DroptimizerSim.track for source="raid") -> the wowaudit wishlist
# "configuration" name that difficulty's report uploads under. See the module docstring's
# "wowaudit wishlist upload" section for why Mythic/Heroic are still uploaded as two separate
# `configuration_name` values even though wowaudit's own report_id/report_uploaded_at fields
# don't distinguish between them once uploaded (see WowauditWishlistUpload's docstring).
_WOWAUDIT_TRACK_CONFIG_NAMES = {"raid-mythic": "Mythic", "raid-heroic": "Heroic"}


def _wowaudit_current_wishlist_state(
    characters: list[dict], wowaudit_id: int | None, spec: str
) -> dict | None:
    """Finds wowaudit's own current `{report_id, report_uploaded_at}` for one character+spec
    inside a GET /v1/wishlists response (see web/wowaudit_client.py:fetch_wishlists), or None if
    nothing's there yet. Confirmed live (2026-08-18) the real per-character shape is flat --
    `{id, name, realm, instances: [{id, name, difficulties: [{difficulty, wishlist: {...}}]}]}`
    -- not the named-multi-configuration `wishlists: [...]` wrapper wowaudit's own example docs
    show; and that `report_id`/`report_uploaded_at` are identical across every difficulty/instance
    entry for a given spec (whichever report was uploaded most recently), even though the
    per-difficulty item/percentage data underneath genuinely differs. So this just reads the
    first difficulty entry with a non-null `report_id` for `spec` it finds, in any instance --
    every entry would give the same answer. `report_uploaded_at`, despite the name, isn't when it
    was posted to wowaudit -- confirmed live it's the underlying report's own creation/
    job-submission timestamp (see WowauditWishlistUpload's docstring for why that's still the
    right freshness signal for the preserve check this feeds).
    """
    character = next((c for c in characters if c.get("id") == wowaudit_id), None)
    if character is None:
        return None
    for instance in character.get("instances", []):
        for entry in instance.get("difficulties", []):
            data = entry.get("wishlist", {})
            report_id = (data.get("report_id") or {}).get(spec)
            if not report_id:
                continue
            uploaded_at_raw = (data.get("report_uploaded_at") or {}).get(spec)
            uploaded_at = None
            if uploaded_at_raw:
                try:
                    uploaded_at = datetime.fromisoformat(
                        uploaded_at_raw.replace("Z", "+00:00")
                    )
                except ValueError:
                    uploaded_at = None
            return {"report_id": report_id, "report_uploaded_at": uploaded_at}
    return None


async def _wowaudit_upload_decision(
    session: AsyncSession,
    characters: list[dict],
    raider: Raider,
    preserve_days: int,
) -> str:
    """Returns "upload" or "preserve" for `raider`'s wowaudit push -- see
    WowauditWishlistUpload's docstring for the full rationale, and why this covers a raider's
    Mythic and Heroic reports together rather than independently. "upload" whenever wowaudit's
    live report_id for this character+spec matches *either* of what this app last pushed
    (`heroic_report_id`/`mythic_report_id`, not just whichever was pushed most recently -- see the
    docstring for why matching either is what makes this order-independent), or there's nothing
    there, or nothing recorded of our own to compare against, or the raider has no `sim_spec` to
    look this up by at all. "preserve" only when wowaudit's live report_id matches neither *and*
    that other report was simmed within `preserve_days`.
    """
    if not raider.sim_spec:
        return "upload"

    live = _wowaudit_current_wishlist_state(
        characters, raider.wowaudit_id, raider.sim_spec
    )
    if live is None:
        return "upload"

    last_pushed = await session.scalar(
        select(WowauditWishlistUpload).where(
            WowauditWishlistUpload.raider_id == raider.id
        )
    )
    if last_pushed is not None and live["report_id"] in (
        last_pushed.heroic_report_id,
        last_pushed.mythic_report_id,
    ):
        return "upload"

    uploaded_at = live["report_uploaded_at"]
    if uploaded_at is None:
        return "upload"
    if datetime.now(timezone.utc) - uploaded_at <= timedelta(days=preserve_days):
        return "preserve"
    return "upload"


async def _raider_wowaudit_reports(
    session: AsyncSession, raider_id: int
) -> list[tuple[str, str]]:
    """Every (configuration_name, report_id) pair /admin/'s "Upload to wowaudit" button can push
    to one raider's wowaudit wishlist: their latest Mythic/Heroic raid DroptimizerSim for a DPS
    raider, or QeUpgradeFinderSim.mythic_report_id/heroic_report_id for a healer -- whichever this
    raider actually has data for. Role isn't checked here: a raider's own sim history already
    reflects which automation (if either) has produced results for them.

    Always returns Heroic before Mythic (when both exist): confirmed live that wowaudit's own
    report_id/report_uploaded_at reflect whichever report was uploaded *last* for a character
    (see WowauditWishlistUpload's docstring), so uploading Heroic first means Mythic -- the more
    complete/authoritative difficulty -- is what wowaudit shows as current, matching what'll still
    be true once a season progresses to Mythic-only sims and Heroic naturally stops being
    reuploaded at all.
    """
    reports_by_config: dict[str, str] = {}

    sims = list(
        await session.scalars(
            select(DroptimizerSim)
            .where(
                DroptimizerSim.raider_id == raider_id,
                DroptimizerSim.source == "raid",
                DroptimizerSim.track.in_(_WOWAUDIT_TRACK_CONFIG_NAMES),
            )
            .order_by(DroptimizerSim.imported_at.desc())
        )
    )
    for sim in sims:
        config_name = _WOWAUDIT_TRACK_CONFIG_NAMES[sim.track]
        reports_by_config.setdefault(config_name, sim.report_id)

    qe_sim = await session.scalar(
        select(QeUpgradeFinderSim).where(QeUpgradeFinderSim.raider_id == raider_id)
    )
    if qe_sim is not None:
        if qe_sim.mythic_report_id:
            reports_by_config.setdefault("Mythic", qe_sim.mythic_report_id)
        if qe_sim.heroic_report_id:
            reports_by_config.setdefault("Heroic", qe_sim.heroic_report_id)

    return [
        (config_name, reports_by_config[config_name])
        for config_name in ("Heroic", "Mythic")
        if config_name in reports_by_config
    ]


async def _upload_raider_wishlists(
    client: httpx.AsyncClient,
    session: AsyncSession,
    raider: Raider,
    characters: list[dict],
    preserve_days: int,
) -> list[dict]:
    """Uploads every (configuration_name, report_id) pair _raider_wowaudit_reports finds for
    `raider` to wowaudit's own wishlist, skipping any that _wowaudit_upload_decision says to
    preserve. Returns one {"config", "status", "error", "report_id"} dict per pair considered
    (`status` one of "uploaded"/"preserved"/"failed"), for the calling route to tally into a
    summary toast/message and, since the WowauditUploadRun log was added, into the persisted
    per-raider detail log too. A successful upload upserts WowauditWishlistUpload so a future
    run's own preserve check has something to compare wowaudit's live state against.

    The preserve decision is made once per raider, not once per (config, report_id) pair: see
    WowauditWishlistUpload's docstring for why wowaudit's own state gives no reliable way to tell
    Mythic and Heroic apart once uploaded. If preserved, every pair is skipped; otherwise every
    pair uploads, Heroic before Mythic (`_raider_wowaudit_reports`'s own fixed order) so Mythic --
    the more complete/authoritative difficulty -- ends up as wowaudit's final "last uploaded"
    state when both are pushed in the same run.
    """
    pairs = await _raider_wowaudit_reports(session, raider.id)
    if not pairs:
        return []

    decision = await _wowaudit_upload_decision(
        session, characters, raider, preserve_days
    )
    if decision == "preserve":
        return [
            {
                "config": config_name,
                "status": "preserved",
                "error": None,
                "report_id": report_id,
            }
            for config_name, report_id in pairs
        ]

    results = []
    for config_name, report_id in pairs:
        try:
            await upload_wishlist_report(
                client,
                report_id=report_id,
                character_id=raider.wowaudit_id,
                character_name=raider.character_name,
                configuration_name=config_name,
            )
        except (httpx.HTTPError, WishlistUploadRejectedError) as exc:
            results.append(
                {
                    "config": config_name,
                    "status": "failed",
                    "error": str(exc),
                    "report_id": report_id,
                }
            )
            continue

        now = datetime.now(timezone.utc)
        existing = await session.scalar(
            select(WowauditWishlistUpload).where(
                WowauditWishlistUpload.raider_id == raider.id
            )
        )
        if existing is None:
            existing = WowauditWishlistUpload(raider_id=raider.id, uploaded_at=now)
            session.add(existing)
        if config_name == "Heroic":
            existing.heroic_report_id = report_id
        else:
            existing.mythic_report_id = report_id
        existing.uploaded_at = now
        await session.commit()
        results.append(
            {
                "config": config_name,
                "status": "uploaded",
                "error": None,
                "report_id": report_id,
            }
        )
    return results


async def run_wowaudit_wishlist_upload(
    session: AsyncSession,
    trigger: str = "manual",
) -> dict[str, int | str | None]:
    """Pushes each active raider's latest Heroic/Mythic raid report to wowaudit's own
    per-character wishlist. See the module docstring's "wowaudit wishlist upload" section for the
    full rationale. A raider with no `wowaudit_id` is skipped outright; one with a `wowaudit_id`
    but no raid DroptimizerSim/QE Live report on file counts toward `skipped` too, since there's
    nothing to upload for them. Every raider is walked (not just wowaudit-linked ones, unlike
    before the WowauditUploadRun log existed) so the persisted log below shows *why* an
    unlinked raider was skipped too, rather than silently omitting them.

    A plain function, not a route: shared by the `/admin/upload-wowaudit-wishlists` button
    (`trigger="manual"`) and the scheduled Droptimizer/QE Live cogs
    (`bot/cogs/sync_droptimizer_sims.py`/`sync_qe_upgrade_finder.py`, `trigger="scheduled"`,
    gated there by `AppSetting.wowaudit_auto_upload_enabled`) so a scheduled sim run also keeps
    wowaudit current without needing an officer to click the button afterward.

    Persists one `WowauditUploadRun` row (overwriting nothing -- see that model's docstring for
    why this isn't updated-in-place like DroptimizerSimRun/QeUpgradeFinderRun) with a
    `{raider, config, status, error, report_id}` entry per raider considered, so /admin/'s
    wowaudit Upload tab can show exactly what was uploaded, what wasn't, and why -- not just the
    aggregate counts this function also still returns for the calling route's own toast message.
    Returns `{"uploaded", "preserved", "failed", "skipped", "error"}`, `error` set only if
    `GET /v1/wishlists` itself couldn't be fetched (nothing was attempted in that case, and no
    run row is persisted either since there's nothing to log).
    """
    raiders = list(
        await session.scalars(
            select(Raider)
            .where(Raider.is_active.is_(True))
            .order_by(Raider.character_name)
        )
    )
    app_settings = await get_app_settings(session)
    started_at = datetime.now(timezone.utc)
    uploaded = 0
    preserved = 0
    failed = 0
    skipped = 0
    log_entries: list[dict] = []

    def _skip(raider: Raider, reason: str) -> None:
        nonlocal skipped
        skipped += 1
        log_entries.append(
            {
                "raider": raider.character_name,
                "config": None,
                "status": "skipped",
                "error": reason,
                "report_id": None,
            }
        )

    async with httpx.AsyncClient(timeout=15) as client:
        try:
            characters = await fetch_wishlists(client)
        except httpx.HTTPError as exc:
            return {
                "uploaded": 0,
                "preserved": 0,
                "failed": 0,
                "skipped": 0,
                "error": str(exc),
            }
        for raider in raiders:
            if raider.wowaudit_id is None:
                _skip(
                    raider,
                    "Not linked to a wowaudit character id: sync roster from wowaudit first.",
                )
                continue
            results = await _upload_raider_wishlists(
                client,
                session,
                raider,
                characters,
                app_settings.wowaudit_wishlist_preserve_days,
            )
            if not results:
                _skip(raider, "No raid report on file to upload.")
                continue
            for result in results:
                log_entries.append({"raider": raider.character_name, **result})
                if result["status"] == "uploaded":
                    uploaded += 1
                elif result["status"] == "preserved":
                    preserved += 1
                else:
                    failed += 1

    session.add(
        WowauditUploadRun(
            started_at=started_at,
            finished_at=datetime.now(timezone.utc),
            trigger=trigger,
            uploaded=uploaded,
            preserved=preserved,
            failed=failed,
            skipped=skipped,
            error=None,
            results=log_entries,
        )
    )
    await session.commit()
    return {
        "uploaded": uploaded,
        "preserved": preserved,
        "failed": failed,
        "skipped": skipped,
        "error": None,
    }


@router.post("/upload-wowaudit-wishlists", response_model=None)
async def upload_wowaudit_wishlists(
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse:
    """Experimental: manual trigger for run_wowaudit_wishlist_upload, see that function's
    docstring for the full rationale.
    """
    result = await run_wowaudit_wishlist_upload(session, trigger="manual")
    if result["error"]:
        error_msg = f"Could not fetch wowaudit wishlists: {result['error']}"
        return RedirectResponse(
            f"/admin/?msg={quote(error_msg)}",
            status_code=303,
        )
    msg = f"Uploaded {result['uploaded']} wishlist(s) to wowaudit."
    if result["preserved"]:
        msg += f" {result['preserved']} preserved (recent raider upload)."
    if result["failed"]:
        msg += f" {result['failed']} failed."
    if result["skipped"]:
        msg += f" {result['skipped']} raider(s) skipped (no report on file)."
    return RedirectResponse(_ok("/admin/", msg), status_code=303)


@router.post("/upload-wowaudit-wishlists-test", response_model=None)
async def upload_wowaudit_wishlists_test(
    raider_id: int = Form(...),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse:
    """Experimental: uploads a single raider's latest Heroic/Mythic report(s) to wowaudit, for
    verifying the upload works before using upload_wowaudit_wishlists's all-raiders flow.
    """
    raider = await session.get(Raider, raider_id)
    if raider is None:
        raise HTTPException(status_code=404, detail="Raider not found")
    if raider.wowaudit_id is None:
        raise HTTPException(
            status_code=400,
            detail=f"{raider.character_name} has no wowaudit_id: sync roster from wowaudit first.",
        )

    app_settings = await get_app_settings(session)
    async with httpx.AsyncClient(timeout=15) as client:
        try:
            characters = await fetch_wishlists(client)
        except httpx.HTTPError as exc:
            return RedirectResponse(
                f"/admin/?msg={quote(f'Could not fetch wowaudit wishlists: {exc}')}",
                status_code=303,
            )
        results = await _upload_raider_wishlists(
            client,
            session,
            raider,
            characters,
            app_settings.wowaudit_wishlist_preserve_days,
        )
    if not results:
        return RedirectResponse(
            _ok("/admin/", f"{raider.character_name} has no report on file to upload."),
            status_code=303,
        )
    uploaded = sum(1 for r in results if r["status"] == "uploaded")
    preserved = sum(1 for r in results if r["status"] == "preserved")
    failed = sum(1 for r in results if r["status"] == "failed")
    msg = f"Uploaded {uploaded} wishlist(s) for {raider.character_name}."
    if preserved:
        msg += f" {preserved} preserved (recent raider upload)."
    if failed:
        msg += f" {failed} failed."
    return RedirectResponse(_ok("/admin/", msg), status_code=303)
