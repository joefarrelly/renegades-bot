from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from bot.cogs.sync_kills import sync_kills
from shared.models import Boss, Raider, RaiderKill, Tier
from web.deps import get_session, require_officer

router = APIRouter(prefix="/kills", dependencies=[Depends(require_officer)])
templates = Jinja2Templates(directory="web/templates")


@router.get("/", response_class=HTMLResponse)
async def kills_overview(
    request: Request,
    season: str | None = None,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    all_seasons = list(
        await session.scalars(select(Tier.season).distinct().order_by(Tier.season))
    )

    if not all_seasons:
        return templates.TemplateResponse(
            "kills/index.html",
            {
                "request": request,
                "user": user,
                "tiers": [],
                "all_seasons": [],
                "current_season": None,
                "boss_data": {},
            },
        )

    if season is None or season not in all_seasons:
        season = all_seasons[-1]

    tiers = list(
        await session.scalars(
            select(Tier)
            .where(Tier.season == season)
            .options(
                selectinload(Tier.bosses).selectinload(Boss.raider_kills),
                selectinload(Tier.expansion),
            )
            .order_by(Tier.order, Tier.name)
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

    boss_data: dict[int, dict] = {}
    for tier in tiers:
        for boss in tier.bosses:
            killed_ids = {rk.raider_id for rk in boss.raider_kills}
            boss_data[boss.id] = {
                "killed": [r for r in raiders if r.id in killed_ids],
                "not_killed": [r for r in raiders if r.id not in killed_ids],
            }

    return templates.TemplateResponse(
        "kills/index.html",
        {
            "request": request,
            "user": user,
            "tiers": tiers,
            "all_seasons": all_seasons,
            "current_season": season,
            "boss_data": boss_data,
        },
    )


@router.post("/sync")
async def trigger_sync(
    season: str = Form(...),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    await sync_kills()
    return RedirectResponse(f"/kills/?season={quote(season, safe='')}", status_code=303)


@router.post("/{boss_id}/mark/{raider_id}")
async def mark_kill(
    boss_id: int,
    raider_id: int,
    season: str = Form(...),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    existing = await session.scalar(
        select(RaiderKill).where(
            RaiderKill.boss_id == boss_id,
            RaiderKill.raider_id == raider_id,
        )
    )
    if existing is None:
        session.add(RaiderKill(boss_id=boss_id, raider_id=raider_id))
        await session.commit()
    return RedirectResponse(f"/kills/?season={quote(season, safe='')}", status_code=303)


@router.post("/{boss_id}/unmark/{raider_id}")
async def unmark_kill(
    boss_id: int,
    raider_id: int,
    season: str = Form(...),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    existing = await session.scalar(
        select(RaiderKill).where(
            RaiderKill.boss_id == boss_id,
            RaiderKill.raider_id == raider_id,
        )
    )
    if existing is not None:
        await session.delete(existing)
        await session.commit()
    return RedirectResponse(f"/kills/?season={quote(season, safe='')}", status_code=303)
