from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from shared.models import Boss, Expansion, Mount, Tier
from web.deps import get_session, require_officer

router = APIRouter(prefix="/setup", dependencies=[Depends(require_officer)])
templates = Jinja2Templates(directory="web/templates")


def _err(url: str, msg: str) -> str:
    return f"{url}?msg={quote(msg)}"


# ── Expansions ────────────────────────────────────────────────────────────────


@router.get("/", response_class=HTMLResponse)
async def setup_index(
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    expansions = list(await session.scalars(select(Expansion).order_by(Expansion.name)))
    return templates.TemplateResponse(
        "setup/index.html",
        {
            "request": request,
            "user": user,
            "expansions": expansions,
            "msg": request.query_params.get("msg"),
        },
    )


@router.post("/expansions")
async def create_expansion(
    name: str = Form(...),
    slug: str = Form(...),
    is_current: Optional[str] = Form(None),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    session.add(Expansion(name=name, slug=slug, is_current=is_current is not None))
    await session.commit()
    return RedirectResponse(url="/setup/", status_code=303)


@router.get("/expansions/{expansion_id}/edit", response_class=HTMLResponse)
async def edit_expansion_form(
    request: Request,
    expansion_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    expansion = await session.get(Expansion, expansion_id)
    return templates.TemplateResponse(
        "setup/expansion_form.html",
        {"request": request, "user": user, "expansion": expansion},
    )


@router.post("/expansions/{expansion_id}/edit")
async def update_expansion(
    expansion_id: int,
    name: str = Form(...),
    slug: str = Form(...),
    is_current: Optional[str] = Form(None),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    expansion = await session.get(Expansion, expansion_id)
    if expansion:
        expansion.name = name
        expansion.slug = slug
        expansion.is_current = is_current is not None
        await session.commit()
    return RedirectResponse(url="/setup/", status_code=303)


@router.post("/expansions/{expansion_id}/delete")
async def delete_expansion(
    expansion_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    expansion = await session.get(Expansion, expansion_id)
    if expansion:
        try:
            await session.delete(expansion)
            await session.commit()
        except IntegrityError:
            await session.rollback()
            return RedirectResponse(
                url=_err("/setup/", "Cannot delete: expansion has tiers"),
                status_code=303,
            )
    return RedirectResponse(url="/setup/", status_code=303)


# ── Tiers ─────────────────────────────────────────────────────────────────────


@router.get("/expansions/{expansion_id}", response_class=HTMLResponse)
async def tiers_index(
    request: Request,
    expansion_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    expansion = await session.scalar(
        select(Expansion)
        .where(Expansion.id == expansion_id)
        .options(selectinload(Expansion.tiers))
    )
    return templates.TemplateResponse(
        "setup/tiers.html",
        {
            "request": request,
            "user": user,
            "expansion": expansion,
            "msg": request.query_params.get("msg"),
        },
    )


@router.post("/tiers")
async def create_tier(
    expansion_id: int = Form(...),
    name: str = Form(...),
    slug: str = Form(...),
    season: str = Form(...),
    is_current: Optional[str] = Form(None),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    session.add(
        Tier(
            expansion_id=expansion_id,
            name=name,
            slug=slug,
            season=season,
            is_current=is_current is not None,
        )
    )
    await session.commit()
    return RedirectResponse(url=f"/setup/expansions/{expansion_id}", status_code=303)


@router.get("/tiers/{tier_id}/edit", response_class=HTMLResponse)
async def edit_tier_form(
    request: Request,
    tier_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    tier = await session.get(Tier, tier_id)
    return templates.TemplateResponse(
        "setup/tier_form.html",
        {"request": request, "user": user, "tier": tier},
    )


@router.post("/tiers/{tier_id}/edit")
async def update_tier(
    tier_id: int,
    name: str = Form(...),
    slug: str = Form(...),
    season: str = Form(...),
    is_current: Optional[str] = Form(None),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    tier = await session.get(Tier, tier_id)
    if tier:
        tier.name = name
        tier.slug = slug
        tier.season = season
        tier.is_current = is_current is not None
        await session.commit()
        return RedirectResponse(
            url=f"/setup/expansions/{tier.expansion_id}", status_code=303
        )
    return RedirectResponse(url="/setup/", status_code=303)


@router.post("/tiers/{tier_id}/delete")
async def delete_tier(
    tier_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    tier = await session.get(Tier, tier_id)
    if tier:
        expansion_id = tier.expansion_id
        try:
            await session.delete(tier)
            await session.commit()
        except IntegrityError:
            await session.rollback()
            return RedirectResponse(
                url=_err(
                    f"/setup/expansions/{expansion_id}",
                    "Cannot delete: tier has bosses",
                ),
                status_code=303,
            )
        return RedirectResponse(
            url=f"/setup/expansions/{expansion_id}", status_code=303
        )
    return RedirectResponse(url="/setup/", status_code=303)


# ── Bosses ────────────────────────────────────────────────────────────────────


@router.get("/tiers/{tier_id}", response_class=HTMLResponse)
async def bosses_index(
    request: Request,
    tier_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    tier = await session.scalar(
        select(Tier)
        .where(Tier.id == tier_id)
        .options(
            selectinload(Tier.bosses).selectinload(Boss.mounts),
            selectinload(Tier.expansion),
        )
    )
    return templates.TemplateResponse(
        "setup/bosses.html",
        {
            "request": request,
            "user": user,
            "tier": tier,
            "msg": request.query_params.get("msg"),
        },
    )


@router.post("/bosses")
async def create_boss(
    tier_id: int = Form(...),
    name: str = Form(...),
    order: int = Form(...),
    is_final: Optional[str] = Form(None),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    session.add(
        Boss(tier_id=tier_id, name=name, order=order, is_final=is_final is not None)
    )
    await session.commit()
    return RedirectResponse(url=f"/setup/tiers/{tier_id}", status_code=303)


@router.get("/bosses/{boss_id}/edit", response_class=HTMLResponse)
async def edit_boss_form(
    request: Request,
    boss_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    boss = await session.get(Boss, boss_id)
    return templates.TemplateResponse(
        "setup/boss_form.html",
        {"request": request, "user": user, "boss": boss},
    )


@router.post("/bosses/{boss_id}/edit")
async def update_boss(
    boss_id: int,
    name: str = Form(...),
    order: int = Form(...),
    is_final: Optional[str] = Form(None),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    boss = await session.get(Boss, boss_id)
    if boss:
        boss.name = name
        boss.order = order
        boss.is_final = is_final is not None
        await session.commit()
        return RedirectResponse(url=f"/setup/tiers/{boss.tier_id}", status_code=303)
    return RedirectResponse(url="/setup/", status_code=303)


@router.post("/bosses/{boss_id}/delete")
async def delete_boss(
    boss_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    boss = await session.get(Boss, boss_id)
    if boss:
        tier_id = boss.tier_id
        try:
            await session.delete(boss)
            await session.commit()
        except IntegrityError:
            await session.rollback()
            return RedirectResponse(
                url=_err(
                    f"/setup/tiers/{tier_id}",
                    "Cannot delete: boss has mounts or kill records",
                ),
                status_code=303,
            )
        return RedirectResponse(url=f"/setup/tiers/{tier_id}", status_code=303)
    return RedirectResponse(url="/setup/", status_code=303)


# ── Mounts ────────────────────────────────────────────────────────────────────


@router.post("/mounts")
async def create_mount(
    boss_id: int = Form(...),
    tier_id: int = Form(...),
    name: str = Form(...),
    drops_per_kill: int = Form(3),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    session.add(Mount(boss_id=boss_id, name=name, drops_per_kill=drops_per_kill))
    await session.commit()
    return RedirectResponse(url=f"/setup/tiers/{tier_id}", status_code=303)


@router.get("/mounts/{mount_id}/edit", response_class=HTMLResponse)
async def edit_mount_form(
    request: Request,
    mount_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    mount = await session.scalar(
        select(Mount).where(Mount.id == mount_id).options(selectinload(Mount.boss))
    )
    return templates.TemplateResponse(
        "setup/mount_form.html",
        {"request": request, "user": user, "mount": mount},
    )


@router.post("/mounts/{mount_id}/edit")
async def update_mount(
    mount_id: int,
    name: str = Form(...),
    drops_per_kill: int = Form(3),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    mount = await session.scalar(
        select(Mount).where(Mount.id == mount_id).options(selectinload(Mount.boss))
    )
    if mount:
        mount.name = name
        mount.drops_per_kill = drops_per_kill
        await session.commit()
        return RedirectResponse(
            url=f"/setup/tiers/{mount.boss.tier_id}", status_code=303
        )
    return RedirectResponse(url="/setup/", status_code=303)


@router.post("/mounts/{mount_id}/delete")
async def delete_mount(
    mount_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    mount = await session.scalar(
        select(Mount).where(Mount.id == mount_id).options(selectinload(Mount.boss))
    )
    if mount:
        tier_id = mount.boss.tier_id
        try:
            await session.delete(mount)
            await session.commit()
        except IntegrityError:
            await session.rollback()
            return RedirectResponse(
                url=_err(
                    f"/setup/tiers/{tier_id}",
                    "Cannot delete: mount has raider status records",
                ),
                status_code=303,
            )
        return RedirectResponse(url=f"/setup/tiers/{tier_id}", status_code=303)
    return RedirectResponse(url="/setup/", status_code=303)
