import logging
from datetime import datetime
from urllib.parse import quote

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.cogs.mounts import sync_mounts
from bot.cogs.sync_kills import sync_gear, sync_kills
from bot.cogs.sync_vault import sync_vault
from bot.raidbots_run_control import reserve_raidbots_run, spawn_raidbots_sim_subprocess
from bot.wcl_phases import sync_boss_example_phases
from bot.wcl_reanalyze import spawn_reanalyze_subprocess
from bot.wcl_talents import sync_talent_nodes
from shared.models import DroptimizerSim, DroptimizerSimRun, OfficerEmail, Raider
from web.app_settings import get_app_settings
from web.config import settings
from web.deps import get_session, require_real_super_admin
from web.discord_client import fetch_all_guild_member_tags

router = APIRouter(prefix="/admin", dependencies=[Depends(require_real_super_admin)])
templates = Jinja2Templates(directory="web/templates")
log = logging.getLogger(__name__)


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
    droptimizer_test_raiders = list(
        await session.scalars(
            select(Raider)
            .where(Raider.is_active.is_(True))
            .order_by(Raider.character_name)
        )
    )
    sim_run_subjects = _sim_run_subjects(latest_sim_run) if latest_sim_run else []
    app_settings = await get_app_settings(session)
    return templates.TemplateResponse(
        "admin/index.html",
        {
            "request": request,
            "user": user,
            "officers": officers,
            "super_admin_email": settings.super_admin_email.lower(),
            "droptimizer_automation_enabled": settings.droptimizer_automation_enabled,
            "latest_sim_run": latest_sim_run,
            "sim_run_subjects": sim_run_subjects,
            "raider_classes": await _raider_classes(
                session, [s["name"] for s in sim_run_subjects]
            ),
            "droptimizer_test_raiders": droptimizer_test_raiders,
            "logs_import_enabled": app_settings.logs_import_enabled,
            "raid_bis_ingest_enabled": app_settings.raid_bis_ingest_enabled,
        },
    )


# Every AppSetting boolean flag that /admin/'s Feature Toggles list is allowed to flip via
# toggle_app_setting below. Checked against this rather than trusting `flag_name` as an
# arbitrary attribute name, since it's passed straight to setattr.
TOGGLEABLE_FLAGS = {"logs_import_enabled", "raid_bis_ingest_enabled"}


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
    Not a plain data-fetch form -- a full redirect to / is needed so the header/nav re-renders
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


@router.post("/sync/kills")
async def sync_kills_now(
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse:
    checked, added = await sync_kills()
    log.info("Kill sync: %d raiders checked, %d new kills", checked, added)
    return RedirectResponse(
        _ok("/admin/", f"Kill sync: {checked} raiders checked, {added} new kills."),
        status_code=303,
    )


@router.post("/sync/mounts")
async def sync_mounts_now(
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse:
    checked, updated = await sync_mounts()
    log.info("Mount sync: %d raiders checked, %d statuses updated", checked, updated)
    return RedirectResponse(
        _ok(
            "/admin/",
            f"Mount sync: {checked} raiders checked, {updated} statuses updated.",
        ),
        status_code=303,
    )


@router.post("/sync/vault")
async def sync_vault_now(
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse:
    """Runs sync_vault() on demand instead of waiting for its own separate 2-hour loop
    (bot/cogs/sync_vault.py) -- not part of the 1am UTC nightly sync loop the other /admin/
    "Sync ..." buttons mirror, so it needs its own trigger here.
    """
    checked, updated = await sync_vault()
    log.info("Vault sync: %d raiders checked, %d rows updated", checked, updated)
    return RedirectResponse(
        _ok(
            "/admin/", f"Vault sync: {checked} raiders checked, {updated} rows updated."
        ),
        status_code=303,
    )


@router.post("/sync/gear")
async def sync_gear_now(
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse:
    """Refreshes RaiderCurrentGear (and race/level) for every active raider -- the same step the
    scheduled 1am UTC loop runs (bot.cogs.sync_kills.run_nightly_sync), on demand rather than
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
    bot/cogs/sync_discord_tags.py -- run here via REST (fetch_all_guild_member_tags) instead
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
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse:
    """Spawns fight reanalysis as a subprocess rather than calling reanalyze_all_fights()
    in-process, since that step is CPU-bound with no `await` in its per-fight loop and would
    otherwise block the web server for the whole pass.
    """
    background_tasks.add_task(spawn_reanalyze_subprocess)
    return RedirectResponse(
        _ok("/admin/", "Fight reanalysis started in the background."), status_code=303
    )


@router.post("/purge-sims")
async def purge_all_sims(
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse:
    """Deletes every ingested DroptimizerSim, for a clean start at the beginning of a new season.

    DroptimizerSim has no season column -- a combined-tile raid sim (raid_instance_id=-91)
    naturally gets replaced as officers re-sim into the next season's tile, but M+ dungeon sims
    (dungeon rotation changes every season) and individually-tiled raid sims don't have anything
    that overwrites them, so they'd otherwise linger as stale prior-season data forever. Wiping
    the table and re-running Droptimizer sims for the roster is simpler than retrofitting season
    scoping onto a model that was deliberately built without it (see DroptimizerSim's docstring).
    RaiderCurrentGear (the nightly Blizzard armory sync) is untouched, so the BIS/Boss Loot tabs
    just show no sim data until the roster is re-simmed.
    """
    result = await session.execute(delete(DroptimizerSim))
    await session.commit()
    log.info("Purged %d DroptimizerSim rows", result.rowcount)
    return RedirectResponse("/admin/", status_code=303)


def _sim_run_subjects(run: DroptimizerSimRun) -> list[dict]:
    """One row per raider/profile the run has touched so far, in the order each was first seen
    across `results` then `pending`, with counts of ingested/failed/skipped/still-pending jobs,
    the per-job detail behind those counts (`jobs`, for the admin page's per-raider collapsible
    section), and whether the pre-batch live gear refresh succeeded (`gear_ok`: True/False/None,
    None meaning this raider never reached that step at all -- see
    scripts/run_raidbots_sims.py:_refresh_raider_gear). Lets the admin page show at a glance
    which subjects are fully done (and how many sims were actually ingested) vs still running,
    since `results`/`pending`/`gear_refresh` alone are just flat per-job/per-raider lists with no
    per-subject rollup. Shared between the index route's initial render and the
    `/raidbots-sim-status` poll target so both use the same grouping.

    A `benign=True` result (see DroptimizerSimRun's docstring) counts toward `skipped`, not
    `failed` -- Raidbots genuinely had nothing to sim for that job, not an automation problem.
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

    # Last entry per raider wins -- only relevant for a retried raider, where a later gear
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
) -> RedirectResponse:
    """Shared body for the four /admin/ Raidbots sim trigger routes below: refuses to start a
    second *run* while one is already in progress (button-triggered or scheduled, see
    bot/cogs/sync_droptimizer_sims.py), so two invocations of the script can't race each other
    and double-submit the same raiders/profiles, then creates the tracking DroptimizerSimRun row
    and spawns the subprocess in the background. reserve_raidbots_run/spawn_raidbots_sim_subprocess
    (bot/raidbots_run_control.py) are shared with that scheduled cog so both trigger paths behave
    identically.
    """
    run = await reserve_raidbots_run(session)
    if run is None:
        return RedirectResponse(
            "/admin/?msg=A+Raidbots+sim+run+is+already+in+progress.", status_code=303
        )

    background_tasks.add_task(spawn_raidbots_sim_subprocess, run.id, mode, target)
    return RedirectResponse("/admin/", status_code=303)


@router.post("/run-raidbots-sims")
async def run_raidbots_sims_now(
    background_tasks: BackgroundTasks,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse:
    """Experimental: starts every Droptimizer job type (bot/raidbots_automation.py:ALL_JOBS --
    raid Mythic, raid Voidforged, both profession levels, and all 8 dungeons' vault/Voidforged
    variants) for every active, Discord-linked, non-healer raider via headless-browser automation
    (bot/raidbots_automation.py, scripts/run_raidbots_sims.py), submitted in capped batches rather
    than one at a time -- see that script's module docstring for why (Raidbots runs multiple
    non-premium submissions in parallel, so there's no need to wait out each job's
    several-minutes-long sim before starting the next). Gated by
    settings.droptimizer_automation_enabled as a quick kill switch.
    """
    if not settings.droptimizer_automation_enabled:
        raise HTTPException(status_code=404, detail="Not found")
    return await _start_raidbots_run(background_tasks, session, None, None)


@router.post("/run-raidbots-sims-test")
async def run_raidbots_sims_test(
    background_tasks: BackgroundTasks,
    raider_id: int = Form(...),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse:
    """Experimental: runs every Droptimizer job type (bot/raidbots_automation.py:ALL_JOBS --
    raid Mythic, raid Voidforged, both profession levels, and all 8 dungeons' vault/Voidforged
    variants) against a single named raider, for verifying new job types work before wiring them
    into run_raidbots_sims_now's real all-raiders flow. Shares the same DroptimizerSimRun
    tracking/subprocess/one-run-at-a-time guard as that route.
    """
    if not settings.droptimizer_automation_enabled:
        raise HTTPException(status_code=404, detail="Not found")

    raider = await session.get(Raider, raider_id)
    if raider is None:
        raise HTTPException(status_code=404, detail="Raider not found")

    return await _start_raidbots_run(
        background_tasks, session, "raider", raider.character_name
    )


@router.post("/run-raidbots-sims-retry-failed")
async def run_raidbots_sims_retry_failed(
    background_tasks: BackgroundTasks,
    source_run_id: int = Form(...),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse:
    """Experimental: re-submits only the (raider/profile, job) pairs that failed on a previous
    Raidbots sim run (see scripts/run_raidbots_sims.py:_retry_work_items), instead of re-running
    that run's every raider's full ALL_JOBS just to retry a handful of flaky jobs. Shares the
    same DroptimizerSimRun tracking/subprocess/one-run-at-a-time guard as run_raidbots_sims_now.
    """
    if not settings.droptimizer_automation_enabled:
        raise HTTPException(status_code=404, detail="Not found")

    return await _start_raidbots_run(
        background_tasks, session, "retry", str(source_run_id)
    )


@router.get("/raidbots-sim-status")
async def raidbots_sim_status(
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> dict:
    """Cheap poll target (same pattern as web/routers/logs.py:latest_pull_id) for the /admin/
    page's Raidbots Droptimizer card, which otherwise only reflected the run state as of the
    last full page load -- a run can take many minutes, so without this an officer had to keep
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
