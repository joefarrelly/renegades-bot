from collections import Counter

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.class_data import ARMOR_TYPE, TIER_TOKEN
from shared.models import MountStatus, Raider
from web.config import settings
from web.deps import get_session, require_officer

router = APIRouter(prefix="/roster", dependencies=[Depends(require_officer)])
templates = Jinja2Templates(directory="web/templates")

VALID_ROLES = {"tank", "healer", "ranged", "melee"}


def _roster_stats(raiders: list[Raider]) -> dict:
    composition: Counter = Counter()
    armor: Counter = Counter()
    tokens: Counter = Counter()

    for r in raiders:
        composition[r.role] += 1
        armor_type = ARMOR_TYPE.get(r.wow_class, "Unknown")
        armor[armor_type] += 1
        token = TIER_TOKEN.get(r.wow_class, "Unknown")
        tokens[token] += 1

    return {
        "composition": {
            "Tank": composition["tank"],
            "Healer": composition["healer"],
            "Ranged": composition["ranged"],
            "Melee": composition["melee"],
            "Total": sum(composition.values()),
        },
        "armor": {k: armor[k] for k in ("Cloth", "Leather", "Mail", "Plate")},
        "tokens": {k: tokens[k] for k in ("Dreadful", "Mystic", "Venerated", "Zenith")},
    }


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
            .where(Raider.is_active == True)  # noqa: E712
            .order_by(Raider.character_name)
        )
    )

    linked_raiders = [r for r in raiders if r.discord_id is not None]

    return templates.TemplateResponse(
        "roster/index.html",
        {
            "request": request,
            "user": user,
            "raiders": raiders,
            "all_raiders": all_raiders,
            "show_all": show_all,
            "officer_max_rank": settings.bnet_officer_max_rank,
            "stats": _roster_stats(linked_raiders),
        },
    )


@router.post("/{raider_id}/role")
async def update_role(
    raider_id: int,
    role: str = Form(...),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    if role not in VALID_ROLES:
        raise HTTPException(status_code=422, detail="Invalid role")
    raider = await session.get(Raider, raider_id)
    if raider is None:
        raise HTTPException(status_code=404, detail="Raider not found")
    raider.role = role
    await session.commit()
    return RedirectResponse("/roster/", status_code=303)


@router.post("/{raider_id}/unlink")
async def unlink_raider(
    raider_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    raider = await session.get(Raider, raider_id)
    if raider is None:
        raise HTTPException(status_code=404, detail="Raider not found")
    raider.discord_id = None
    raider.discord_id_locked = False
    await session.commit()
    return RedirectResponse("/roster/", status_code=303)


@router.post("/{raider_id}/deactivate")
async def deactivate_raider(
    raider_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    raider = await session.get(Raider, raider_id)
    if raider is None:
        raise HTTPException(status_code=404, detail="Raider not found")
    raider.is_active = False
    raider.discord_id = None
    raider.discord_id_locked = False
    await session.commit()
    return RedirectResponse("/roster/", status_code=303)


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

    # Transfer mount statuses from source to target, merging where target already has a row
    source_statuses = list(
        await session.scalars(
            select(MountStatus).where(MountStatus.raider_id == source.id)
        )
    )
    for src_status in source_statuses:
        target_status = await session.scalar(
            select(MountStatus).where(
                MountStatus.raider_id == target.id,
                MountStatus.mount_id == src_status.mount_id,
            )
        )
        if target_status is None:
            src_status.raider_id = target.id
        else:
            target_status.wants_mount = (
                target_status.wants_mount or src_status.wants_mount
            )
            target_status.has_mount = target_status.has_mount or src_status.has_mount
            await session.delete(src_status)

    await session.commit()
    return RedirectResponse("/roster/", status_code=303)
