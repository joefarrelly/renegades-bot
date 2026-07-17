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
from bot.cogs.sync_kills import sync_kills
from shared.models import Boss, Mount, MountStatus, Raider, Tier
from web.deps import get_session, require_officer

router = APIRouter(prefix="/checks", dependencies=[Depends(require_officer)])
templates = Jinja2Templates(directory="web/templates")


def _err(url: str, msg: str) -> str:
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}msg={quote(msg)}"


def _ok(url: str, msg: str) -> str:
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}msg={quote(msg)}&type=success"


async def _kills_context(session: AsyncSession, season: str | None) -> dict:
    all_seasons = list(
        await session.scalars(select(Tier.season).distinct().order_by(Tier.season))
    )

    if not all_seasons:
        return {
            "tiers": [],
            "all_seasons": [],
            "current_season": None,
            "boss_data": {},
        }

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

    return {
        "tiers": tiers,
        "all_seasons": all_seasons,
        "current_season": season,
        "boss_data": boss_data,
    }


async def _mounts_context(session: AsyncSession) -> dict:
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
    # as still wanting/having a mount -- same reasoning as kills' boss_data, which only ever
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
    return {"mounts": mounts, "raiders": raiders}


@router.get("/", response_class=HTMLResponse)
async def checks_index(
    request: Request,
    season: str | None = None,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    context = {"request": request, "user": user}
    context.update(await _kills_context(session, season))
    context.update(await _mounts_context(session))
    return templates.TemplateResponse("checks/index.html", context)


@router.post("/sync", response_model=None)
async def sync_all(
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    try:
        # sync_kills()/sync_mounts() swallow a Blizzard token failure per-raider and just
        # return (0, 0), so a real auth/API failure would otherwise look identical to "nothing
        # to sync" -- check the token up front to give the button a real error to report.
        await get_token()
    except httpx.HTTPError as exc:
        return RedirectResponse(
            _err("/checks/", f"Blizzard API error: {exc}"), status_code=303
        )

    checked, kills_added = await sync_kills()
    _, mounts_updated = await sync_mounts()
    return RedirectResponse(
        _ok(
            "/checks/",
            f"Synced {checked} raiders: {kills_added} new kills, "
            f"{mounts_updated} mount statuses updated.",
        ),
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


@router.post("/mounts/{mount_id}/want/{raider_id}")
async def set_want(
    mount_id: int,
    raider_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    await _set_wants(session, mount_id, raider_id, wants=True)
    return RedirectResponse("/checks/", status_code=303)


@router.post("/mounts/{mount_id}/pass/{raider_id}")
async def set_pass(
    mount_id: int,
    raider_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    await _set_wants(session, mount_id, raider_id, wants=False)
    return RedirectResponse("/checks/", status_code=303)


@router.post("/mounts/{mount_id}/add-raider")
async def add_raider_to_mount(
    mount_id: int,
    raider_id: int = Form(...),
    wants: str = Form("want"),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    await _set_wants(session, mount_id, raider_id, wants=(wants == "want"))
    return RedirectResponse("/checks/", status_code=303)
