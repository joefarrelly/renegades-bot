from base64 import b64encode
from urllib.parse import quote

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from bot.wcl_reanalyze import lookup_ability, reanalyze_all_fights
from shared.models import Boss, Expansion, LogsConsumable, Mount, Tier
from web.config import settings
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
    mounts = list(await session.scalars(select(Mount).order_by(Mount.name)))
    consumables = list(
        await session.scalars(select(LogsConsumable).order_by(LogsConsumable.name))
    )
    return templates.TemplateResponse(
        "setup/index.html",
        {
            "request": request,
            "user": user,
            "expansions": expansions,
            "mounts": mounts,
            "consumables": consumables,
            "msg": request.query_params.get("msg"),
        },
    )


@router.post("/expansions")
async def create_expansion(
    name: str = Form(...),
    slug: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    session.add(Expansion(name=name, slug=slug))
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
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    expansion = await session.get(Expansion, expansion_id)
    if expansion:
        expansion.name = name
        expansion.slug = slug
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
    order: int = Form(0),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    session.add(
        Tier(
            expansion_id=expansion_id, name=name, slug=slug, season=season, order=order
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
    order: int = Form(0),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    tier = await session.get(Tier, tier_id)
    if tier:
        tier.name = name
        tier.slug = slug
        tier.season = season
        tier.order = order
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
            selectinload(Tier.bosses),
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
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    session.add(Boss(tier_id=tier_id, name=name, order=order))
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
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    boss = await session.get(Boss, boss_id)
    if boss:
        boss.name = name
        boss.order = order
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
                    "Cannot delete: boss has kill records",
                ),
                status_code=303,
            )
        return RedirectResponse(url=f"/setup/tiers/{tier_id}", status_code=303)
    return RedirectResponse(url="/setup/", status_code=303)


# ── Mounts (standalone) ───────────────────────────────────────────────────────


@router.get("/mounts/search")
async def search_mounts(
    q: str = Query(..., min_length=2),
    user: dict = Depends(require_officer),
) -> JSONResponse:
    credentials = b64encode(
        f"{settings.bnet_client_id}:{settings.bnet_client_secret}".encode()
    ).decode()
    async with httpx.AsyncClient(timeout=10) as client:
        token_resp = await client.post(
            "https://oauth.battle.net/token",
            headers={"Authorization": f"Basic {credentials}"},
            data={"grant_type": "client_credentials"},
        )
        token_resp.raise_for_status()
        token = token_resp.json()["access_token"]

        index_resp = await client.get(
            f"https://{settings.bnet_region}.api.blizzard.com/data/wow/mount/index",
            params={"namespace": f"static-{settings.bnet_region}", "locale": "en_US"},
            headers={"Authorization": f"Bearer {token}"},
        )

    index_resp.raise_for_status()
    needle = q.lower()
    results = [
        {"id": m["id"], "name": m["name"]}
        for m in index_resp.json().get("mounts", [])
        if needle in m["name"].lower()
    ]
    results.sort(key=lambda r: r["name"])
    return JSONResponse(results)


@router.post("/mounts")
async def create_mount(
    name: str = Form(...),
    drops_per_kill: int = Form(3),
    blizzard_mount_id: int | None = Form(None),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    session.add(
        Mount(
            name=name,
            drops_per_kill=drops_per_kill,
            blizzard_mount_id=blizzard_mount_id,
        )
    )
    await session.commit()
    return RedirectResponse(url="/setup/", status_code=303)


@router.get("/mounts/{mount_id}/edit", response_class=HTMLResponse)
async def edit_mount_form(
    request: Request,
    mount_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    mount = await session.get(Mount, mount_id)
    return templates.TemplateResponse(
        "setup/mount_form.html",
        {"request": request, "user": user, "mount": mount},
    )


@router.post("/mounts/{mount_id}/edit")
async def update_mount(
    mount_id: int,
    name: str = Form(...),
    drops_per_kill: int = Form(3),
    blizzard_mount_id: int | None = Form(None),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    mount = await session.get(Mount, mount_id)
    if mount:
        mount.name = name
        mount.drops_per_kill = drops_per_kill
        mount.blizzard_mount_id = blizzard_mount_id
        await session.commit()
    return RedirectResponse(url="/setup/", status_code=303)


@router.post("/mounts/{mount_id}/delete")
async def delete_mount(
    mount_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    mount = await session.get(Mount, mount_id)
    if mount:
        try:
            await session.delete(mount)
            await session.commit()
        except IntegrityError:
            await session.rollback()
            return RedirectResponse(
                url=_err("/setup/", "Cannot delete: mount has raider status records"),
                status_code=303,
            )
    return RedirectResponse(url="/setup/", status_code=303)


# ── Logs Consumables ─────────────────────────────────────────────────────────


@router.get("/consumables/search")
async def search_consumables(
    q: str = Query(..., min_length=2),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> JSONResponse:
    """Search ability names that have actually appeared in our own ingested logs (Casts
    events), rather than requiring officers to type/guess the exact WCL spelling.
    """
    result = await session.execute(
        text(
            """
            SELECT DISTINCT elem->>'ability_name' AS name, elem->>'ability_icon' AS icon
            FROM fight_raw_events, jsonb_array_elements(casts::jsonb) AS elem
            WHERE elem->>'ability_name' ILIKE :q
            ORDER BY name
            LIMIT 30
            """
        ),
        {"q": f"%{q}%"},
    )
    return JSONResponse([{"name": row.name, "icon": row.icon} for row in result])


@router.post("/consumables")
async def create_consumable(
    background_tasks: BackgroundTasks,
    name: str = Form(...),
    kind: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    ability_id, icon = await lookup_ability(session, name)
    session.add(LogsConsumable(name=name, kind=kind, ability_id=ability_id, icon=icon))
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        return RedirectResponse(
            url=_err("/setup/", f"A consumable named {name} already exists"),
            status_code=303,
        )
    # Re-applies the new consumable to already-ingested pulls (no WCL API calls), not just
    # future ingests -- otherwise an officer adding a healthstone/potion wouldn't see it on
    # any pull logged before today.
    background_tasks.add_task(reanalyze_all_fights)
    return RedirectResponse(url="/setup/", status_code=303)


@router.get("/consumables/{consumable_id}/edit", response_class=HTMLResponse)
async def edit_consumable_form(
    request: Request,
    consumable_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    consumable = await session.get(LogsConsumable, consumable_id)
    return templates.TemplateResponse(
        "setup/consumable_form.html",
        {"request": request, "user": user, "consumable": consumable},
    )


@router.post("/consumables/{consumable_id}/edit")
async def update_consumable(
    background_tasks: BackgroundTasks,
    consumable_id: int,
    name: str = Form(...),
    kind: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    consumable = await session.get(LogsConsumable, consumable_id)
    if consumable:
        consumable.name = name
        consumable.kind = kind
        consumable.ability_id, consumable.icon = await lookup_ability(session, name)
        await session.commit()
        background_tasks.add_task(reanalyze_all_fights)
    return RedirectResponse(url="/setup/", status_code=303)


@router.post("/consumables/{consumable_id}/delete")
async def delete_consumable(
    background_tasks: BackgroundTasks,
    consumable_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    consumable = await session.get(LogsConsumable, consumable_id)
    if consumable:
        await session.delete(consumable)
        await session.commit()
        background_tasks.add_task(reanalyze_all_fights)
    return RedirectResponse(url="/setup/", status_code=303)


# ── Blizzard Import ───────────────────────────────────────────────────────────


async def _bnet_token() -> str:
    credentials = b64encode(
        f"{settings.bnet_client_id}:{settings.bnet_client_secret}".encode()
    ).decode()
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            "https://oauth.battle.net/token",
            headers={"Authorization": f"Basic {credentials}"},
            data={"grant_type": "client_credentials"},
        )
        resp.raise_for_status()
        return resp.json()["access_token"]


async def _bnet_get(token: str, path: str) -> dict:
    region = settings.bnet_region
    async with httpx.AsyncClient() as client:
        resp = await client.get(
            f"https://{region}.api.blizzard.com{path}",
            params={"namespace": f"static-{region}", "locale": "en_US"},
            headers={"Authorization": f"Bearer {token}"},
        )
        resp.raise_for_status()
        return resp.json()


@router.get("/import/", response_class=HTMLResponse)
async def import_index(
    request: Request,
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    try:
        token = await _bnet_token()
        data = await _bnet_get(token, "/data/wow/journal-expansion/index")
        expansions = sorted(data.get("tiers", []), key=lambda e: e["name"])
    except httpx.HTTPError as exc:
        return templates.TemplateResponse(
            "setup/import_expansions.html",
            {"request": request, "user": user, "expansions": [], "error": str(exc)},
        )
    return templates.TemplateResponse(
        "setup/import_expansions.html",
        {"request": request, "user": user, "expansions": expansions, "error": None},
    )


@router.get("/import/{expansion_id}", response_class=HTMLResponse)
async def import_preview(
    request: Request,
    expansion_id: int,
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    try:
        token = await _bnet_token()
        exp_data = await _bnet_get(token, f"/data/wow/journal-expansion/{expansion_id}")
        raids = []
        for inst_ref in exp_data.get("raids", []):
            inst = await _bnet_get(
                token, f"/data/wow/journal-instance/{inst_ref['id']}"
            )
            raids.append(
                {
                    "id": inst_ref["id"],
                    "name": inst.get("name", ""),
                    "boss_count": len(inst.get("encounters", [])),
                }
            )
    except httpx.HTTPError as exc:
        return templates.TemplateResponse(
            "setup/import_raids.html",
            {
                "request": request,
                "user": user,
                "expansion_id": expansion_id,
                "expansion_name": "",
                "raids": [],
                "error": str(exc),
            },
        )
    return templates.TemplateResponse(
        "setup/import_raids.html",
        {
            "request": request,
            "user": user,
            "expansion_id": expansion_id,
            "expansion_name": exp_data.get("name", ""),
            "raids": raids,
            "error": None,
        },
    )


@router.post("/import/{expansion_id}")
async def import_seed(
    expansion_id: int,
    season: str = Form(...),
    instance_ids: list[int] = Form(...),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    try:
        token = await _bnet_token()
        exp_data = await _bnet_get(token, f"/data/wow/journal-expansion/{expansion_id}")
    except httpx.HTTPError as exc:
        return RedirectResponse(
            url=_err("/setup/import/", f"Blizzard API error: {exc}"), status_code=303
        )

    exp_name = exp_data.get("name", "")
    exp_slug = exp_name.lower().replace(" ", "-").replace("'", "")

    expansion = await session.scalar(
        select(Expansion).where(Expansion.slug == exp_slug)
    )
    if expansion is None:
        expansion = Expansion(name=exp_name, slug=exp_slug)
        session.add(expansion)
        await session.flush()

    for inst_ref in exp_data.get("raids", []):
        if inst_ref["id"] not in instance_ids:
            continue
        try:
            inst = await _bnet_get(
                token, f"/data/wow/journal-instance/{inst_ref['id']}"
            )
        except httpx.HTTPError:
            continue

        inst_name = inst.get("name", "")
        inst_slug = inst_name.lower().replace(" ", "-").replace("'", "")

        tier = await session.scalar(select(Tier).where(Tier.slug == inst_slug))
        if tier is None:
            tier = Tier(
                expansion_id=expansion.id,
                name=inst_name,
                slug=inst_slug,
                season=season,
            )
            session.add(tier)
            await session.flush()

        for order, enc in enumerate(inst.get("encounters", []), start=1):
            enc_name = enc["name"]
            boss = await session.scalar(
                select(Boss).where(Boss.tier_id == tier.id, Boss.name == enc_name)
            )
            if boss is None:
                session.add(
                    Boss(
                        tier_id=tier.id,
                        name=enc_name,
                        order=order,
                    )
                )

    await session.commit()
    return RedirectResponse(url="/setup/", status_code=303)
