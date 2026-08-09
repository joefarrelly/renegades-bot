from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from shared.models import BoeItem
from web.deps import get_session, require_officer
from web.season import resolve_season

router = APIRouter(prefix="/boes", dependencies=[Depends(require_officer)])
templates = Jinja2Templates(directory="web/templates")


@router.get("/", response_class=HTMLResponse)
async def boes_index(
    request: Request,
    expansion: str | None = None,
    season: str | None = None,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    all_seasons, season = await resolve_season(session, expansion, season)

    query = select(BoeItem).options(joinedload(BoeItem.raider))
    if season is not None:
        query = query.where(BoeItem.season_id == season.id)
    boes = list(await session.scalars(query.order_by(BoeItem.looted_at.desc())))
    return templates.TemplateResponse(
        "boes/index.html",
        {
            "request": request,
            "user": user,
            "boes": boes,
            "all_seasons": all_seasons,
            "current_season": season,
        },
    )


@router.post("/{boe_id}/sell")
async def mark_sold(
    boe_id: int,
    sale_amount: int = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    boe = await session.get(BoeItem, boe_id)
    if boe and boe.sold_at is None:
        boe.sale_amount = sale_amount
        boe.sold_at = datetime.now(timezone.utc)
        boe.notification_sent = False
        await session.commit()
    return RedirectResponse(url="/boes/", status_code=303)


@router.post("/{boe_id}/traded")
async def mark_traded(
    boe_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    boe = await session.get(BoeItem, boe_id)
    if boe and boe.sold_at is not None and not boe.gold_traded:
        boe.gold_traded = True
        boe.gold_traded_at = datetime.now(timezone.utc)
        await session.commit()
    return RedirectResponse(url="/boes/", status_code=303)


@router.post("/{boe_id}/deposit")
async def mark_deposited(
    boe_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    boe = await session.get(BoeItem, boe_id)
    if boe and boe.sold_at is not None and not boe.guild_cut_deposited:
        boe.guild_cut_deposited = True
        boe.guild_cut_deposited_at = datetime.now(timezone.utc)
        await session.commit()
    return RedirectResponse(url="/boes/", status_code=303)


@router.post("/{boe_id}/delete")
async def delete_boe(
    boe_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    boe = await session.get(BoeItem, boe_id)
    if boe:
        await session.delete(boe)
        await session.commit()
    return RedirectResponse(url="/boes/", status_code=303)
