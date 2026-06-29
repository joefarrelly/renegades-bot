from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.models import Raider
from web.config import settings
from web.deps import get_session, require_officer

router = APIRouter(prefix="/roster", dependencies=[Depends(require_officer)])
templates = Jinja2Templates(directory="web/templates")


@router.get("/", response_class=HTMLResponse)
async def roster_index(
    request: Request,
    show_all: bool = False,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    query = select(Raider).order_by(Raider.bnet_rank, Raider.character_name)
    if not show_all:
        query = query.where(Raider.is_active == True, Raider.discord_id.is_not(None))  # noqa: E712
    raiders = list(await session.scalars(query))
    return templates.TemplateResponse(
        "roster/index.html",
        {
            "request": request,
            "user": user,
            "raiders": raiders,
            "show_all": show_all,
            "officer_max_rank": settings.bnet_officer_max_rank,
        },
    )
