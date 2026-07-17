import logging
from datetime import datetime

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.cogs.mounts import sync_mounts
from bot.cogs.sync_kills import sync_kills
from bot.wcl_phases import sync_boss_example_phases
from bot.wcl_reanalyze import spawn_reanalyze_subprocess
from bot.wcl_talents import sync_talent_nodes
from shared.models import OfficerEmail, Raider
from web.config import settings
from web.deps import get_session, require_real_super_admin
from web.discord_client import fetch_all_guild_member_tags

router = APIRouter(prefix="/admin", dependencies=[Depends(require_real_super_admin)])
templates = Jinja2Templates(directory="web/templates")
log = logging.getLogger(__name__)


@router.get("/", response_class=HTMLResponse)
async def admin_index(
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> HTMLResponse:
    officers = list(
        await session.scalars(select(OfficerEmail).order_by(OfficerEmail.email))
    )
    return templates.TemplateResponse(
        "admin/index.html",
        {
            "request": request,
            "user": user,
            "officers": officers,
            "super_admin_email": settings.super_admin_email.lower(),
        },
    )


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


@router.post("/run-nightly-sync")
async def run_nightly_sync_now(
    background_tasks: BackgroundTasks,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> RedirectResponse:
    """Runs the same steps as the scheduled 1am UTC loop (bot/cogs/sync_kills.py) on demand,
    instead of waiting for it -- e.g. to pick up a boss nerf/tuning pass into the cached
    Position Window phase dropdowns right away. Awaits every I/O-bound step directly (same as
    the "Sync from Blizzard" button in /checks/) but spawns fight reanalysis as a subprocess
    rather than calling reanalyze_all_fights() in-process, since that step is CPU-bound with no
    `await` in its per-fight loop and would otherwise block the web server for the whole pass.
    Also refreshes Raider.discord_tag, normally the separate 1:10am UTC loop in
    bot/cogs/sync_discord_tags.py -- run here via REST (fetch_all_guild_member_tags) instead
    of that loop's gateway member cache, since the web process has no gateway connection.
    """
    checked, added = await sync_kills()
    log.info("Kill sync: %d raiders checked, %d new kills", checked, added)
    checked, updated = await sync_mounts()
    log.info("Mount sync: %d raiders checked, %d statuses updated", checked, updated)
    node_count, cooldown_count = await sync_talent_nodes()
    log.info("Talent node sync: %d nodes, %d cooldowns", node_count, cooldown_count)
    checked, updated = await sync_boss_example_phases()
    log.info("Boss phase cache: %d bosses checked, %d updated", checked, updated)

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

    background_tasks.add_task(spawn_reanalyze_subprocess)
    return RedirectResponse("/admin/", status_code=303)
