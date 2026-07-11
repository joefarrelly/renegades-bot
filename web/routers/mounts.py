from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from bot.blizzard import get_token
from bot.cogs.mounts import sync_mounts
from shared.models import Mount, MountStatus, Raider
from web.deps import get_session, require_officer

router = APIRouter(prefix="/mounts", dependencies=[Depends(require_officer)])
templates = Jinja2Templates(directory="web/templates")


def _err(url: str, msg: str) -> str:
    return f"{url}?msg={quote(msg)}"


def _ok(url: str, msg: str) -> str:
    return f"{url}?msg={quote(msg)}&type=success"


@router.get("/", response_class=HTMLResponse)
async def mount_overview(
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    mounts = list(
        await session.scalars(
            select(Mount)
            .options(
                selectinload(Mount.raider_statuses).selectinload(MountStatus.raider)
            )
            .order_by(Mount.name)
        )
    )
    # A raider deactivated (e.g. dropped from wowaudit's tracked roster) keeps their historical
    # MountStatus rows rather than having them deleted, but the tracker should stop showing them
    # as still wanting/having a mount -- same reasoning as kills.py's boss_data, which only ever
    # builds its killed/not_killed lists from the active raiders list.
    for mount in mounts:
        mount.active_statuses = [s for s in mount.raider_statuses if s.raider.is_active]

    raiders = list(
        await session.scalars(
            select(Raider)
            .where(
                Raider.is_active == True,  # noqa: E712
                Raider.discord_id.is_not(None),
            )
            .order_by(Raider.character_name)
        )
    )
    return templates.TemplateResponse(
        "mounts/index.html",
        {"request": request, "user": user, "mounts": mounts, "raiders": raiders},
    )


@router.post("/sync")
async def trigger_sync(
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    try:
        # sync_mounts() swallows a Blizzard token failure per-raider and just returns (0, 0),
        # so a real auth/API failure would otherwise look identical to "nothing to sync" --
        # check the token up front to give the button a real error to report.
        await get_token()
    except httpx.HTTPError as exc:
        return RedirectResponse(
            _err("/mounts/", f"Blizzard API error: {exc}"), status_code=303
        )

    checked, updated = await sync_mounts()
    return RedirectResponse(
        _ok("/mounts/", f"Synced {checked} raiders, {updated} statuses updated."),
        status_code=303,
    )


async def _set_wants(
    session: AsyncSession, mount_id: int, raider_id: int, wants: bool
) -> None:
    status = await session.scalar(
        select(MountStatus).where(
            MountStatus.mount_id == mount_id,
            MountStatus.raider_id == raider_id,
        )
    )
    if status is None:
        session.add(
            MountStatus(mount_id=mount_id, raider_id=raider_id, wants_mount=wants)
        )
    elif not status.has_mount:
        status.wants_mount = wants
    await session.commit()


@router.post("/{mount_id}/want/{raider_id}")
async def set_want(
    mount_id: int,
    raider_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    await _set_wants(session, mount_id, raider_id, wants=True)
    return RedirectResponse("/mounts/", status_code=303)


@router.post("/{mount_id}/pass/{raider_id}")
async def set_pass(
    mount_id: int,
    raider_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    await _set_wants(session, mount_id, raider_id, wants=False)
    return RedirectResponse("/mounts/", status_code=303)


@router.post("/{mount_id}/add-raider")
async def add_raider_to_mount(
    mount_id: int,
    raider_id: int = Form(...),
    wants: str = Form("want"),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    await _set_wants(session, mount_id, raider_id, wants=(wants == "want"))
    return RedirectResponse("/mounts/", status_code=303)
