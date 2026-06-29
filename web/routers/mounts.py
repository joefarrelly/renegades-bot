from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from bot.cogs.mounts import sync_mounts
from shared.models import Mount, MountStatus, Raider
from web.deps import get_session, require_officer

router = APIRouter(prefix="/mounts", dependencies=[Depends(require_officer)])
templates = Jinja2Templates(directory="web/templates")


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
    await sync_mounts()
    return RedirectResponse("/mounts/", status_code=303)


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
