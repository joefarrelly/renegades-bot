from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from bot.blizzard import get_token
from bot.cogs.sync_kills import sync_kills
from shared.models import Boss, Raider, Tier
from web.deps import get_session, require_officer

router = APIRouter(prefix="/kills", dependencies=[Depends(require_officer)])
templates = Jinja2Templates(directory="web/templates")


def _err(url: str, msg: str) -> str:
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}msg={quote(msg)}"


def _ok(url: str, msg: str) -> str:
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}msg={quote(msg)}&type=success"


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
    base_url = f"/kills/?season={quote(season, safe='')}"
    try:
        # sync_kills() swallows a Blizzard token failure per-raider and just returns (0, 0),
        # so a real auth/API failure would otherwise look identical to "nothing to sync" --
        # check the token up front to give the button a real error to report.
        await get_token()
    except httpx.HTTPError as exc:
        return RedirectResponse(
            _err(base_url, f"Blizzard API error: {exc}"), status_code=303
        )

    checked, added = await sync_kills()
    return RedirectResponse(
        _ok(base_url, f"Synced {checked} raiders, {added} new kills."),
        status_code=303,
    )
