from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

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


@router.post("/{mount_id}/award/{raider_id}")
async def award_mount(
    mount_id: int,
    raider_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    status = await session.scalar(
        select(MountStatus).where(
            MountStatus.mount_id == mount_id,
            MountStatus.raider_id == raider_id,
        )
    )
    if status is None:
        status = MountStatus(mount_id=mount_id, raider_id=raider_id)
        session.add(status)
    status.has_mount = True
    status.wants_mount = False
    await session.commit()
    return RedirectResponse("/mounts/", status_code=303)


@router.post("/{mount_id}/revoke/{raider_id}")
async def revoke_mount(
    mount_id: int,
    raider_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    status = await session.scalar(
        select(MountStatus).where(
            MountStatus.mount_id == mount_id,
            MountStatus.raider_id == raider_id,
        )
    )
    if status is not None:
        status.has_mount = False
        status.wants_mount = True
        await session.commit()
    return RedirectResponse("/mounts/", status_code=303)


@router.post("/{mount_id}/add-raider")
async def add_raider_to_mount(
    mount_id: int,
    raider_id: int = Form(...),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    status = await session.scalar(
        select(MountStatus).where(
            MountStatus.mount_id == mount_id,
            MountStatus.raider_id == raider_id,
        )
    )
    if status is None:
        session.add(
            MountStatus(mount_id=mount_id, raider_id=raider_id, wants_mount=True)
        )
    else:
        status.wants_mount = True
    await session.commit()
    return RedirectResponse("/mounts/", status_code=303)
