from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from shared.models import Boss, Mount, MountStatus, Tier
from web.deps import get_session, require_officer

router = APIRouter(prefix="/mounts", dependencies=[Depends(require_officer)])
templates = Jinja2Templates(directory="web/templates")


@router.get("/", response_class=HTMLResponse)
async def mount_overview(
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    tiers = await session.scalars(
        select(Tier)
        .where(Tier.is_current == True)  # noqa: E712
        .options(
            selectinload(Tier.bosses)
            .selectinload(Boss.mounts)
            .selectinload(Mount.raider_statuses)
            .selectinload(MountStatus.raider)
        )
    )
    return templates.TemplateResponse(
        "mounts/index.html",
        {"request": request, "user": user, "tiers": list(tiers)},
    )
