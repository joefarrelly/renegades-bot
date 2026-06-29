from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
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

    all_raiders = list(
        await session.scalars(
            select(Raider)
            .where(Raider.is_active == True)
            .order_by(Raider.character_name)  # noqa: E712
        )
    )

    return templates.TemplateResponse(
        "roster/index.html",
        {
            "request": request,
            "user": user,
            "raiders": raiders,
            "all_raiders": all_raiders,
            "show_all": show_all,
            "officer_max_rank": settings.bnet_officer_max_rank,
        },
    )


@router.post("/{raider_id}/relink")
async def relink_raider(
    raider_id: int,
    target_raider_id: int = Form(...),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    source = await session.get(Raider, raider_id)
    if source is None or source.discord_id is None:
        raise HTTPException(status_code=404, detail="Raider not found or not linked")

    target = await session.get(Raider, target_raider_id)
    if target is None:
        raise HTTPException(status_code=404, detail="Target raider not found")

    if target.discord_id is not None and target.id != source.id:
        raise HTTPException(
            status_code=409, detail="Target raider already has a Discord link"
        )

    discord_id = source.discord_id
    source.discord_id = None
    source.discord_id_locked = False
    await session.flush()

    target.discord_id = discord_id
    target.discord_id_locked = True

    await session.commit()
    return RedirectResponse("/roster/", status_code=303)
