import datetime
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
from bot.cogs.sync_vault import sync_vault
from shared.models import Boss, Mount, MountStatus, Raider, Tier, WeeklyVault
from shared.vault import current_week_start
from web.deps import get_session, require_officer
from web.season import resolve_season

# Real vault mechanics: N distinct bosses killed / M+ dungeons run this week unlocks each of the
# 3 reward slots, valued at the highest difficulty/keystone level among the kills/runs counted
# toward that slot.
_RAID_SLOT_THRESHOLDS = (2, 4, 6)
_MPLUS_SLOT_THRESHOLDS = (1, 4, 8)
_DIFFICULTY_RANK = {"LFR": 0, "NORMAL": 1, "HEROIC": 2, "MYTHIC": 3}
# The officer-set weekly requirement: fill all 3 M+ vault slots at this keystone level or above.
# Raid slots aren't checked against a requirement -- which bosses get killed is dictated by the
# roster/officers, not a raider's own choice, so there's nothing to hold an individual to there.
_MPLUS_REQUIREMENT_LEVEL = 10

router = APIRouter(prefix="/checks", dependencies=[Depends(require_officer)])
templates = Jinja2Templates(directory="web/templates")


def _err(url: str, msg: str) -> str:
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}msg={quote(msg)}"


def _ok(url: str, msg: str) -> str:
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}msg={quote(msg)}&type=success"


async def _kills_context(session: AsyncSession, season: str | None) -> dict:
    all_seasons, season = await resolve_season(session, season)
    if season is None:
        return {
            "tiers": [],
            "all_seasons": [],
            "current_season": None,
            "boss_data": {},
        }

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


def _raid_slot_cells(raid_kills: list[dict]) -> list[dict]:
    ranked = sorted(
        raid_kills,
        key=lambda k: _DIFFICULTY_RANK.get(k["difficulty"], -1),
        reverse=True,
    )
    return [
        {"text": ranked[threshold - 1]["difficulty"].title()}
        if len(ranked) >= threshold
        else {"text": "-"}
        for threshold in _RAID_SLOT_THRESHOLDS
    ]


def _mplus_slot_cells(mplus_runs: list[dict]) -> list[dict]:
    ranked = sorted(mplus_runs, key=lambda r: r["keystone_level"], reverse=True)
    return [
        {"text": f"+{ranked[threshold - 1]['keystone_level']}"}
        if len(ranked) >= threshold
        else {"text": "-"}
        for threshold in _MPLUS_SLOT_THRESHOLDS
    ]


def _meets_mplus_requirement(mplus_runs: list[dict]) -> bool:
    """All 3 M+ vault slots filled at _MPLUS_REQUIREMENT_LEVEL or above -- since slots are the
    1st/4th/8th-highest run this week, this is equivalent to having at least 8 runs where the
    8th-highest itself clears the bar (the 1st/4th are then guaranteed to as well).
    """
    if len(mplus_runs) < _MPLUS_SLOT_THRESHOLDS[-1]:
        return False
    ranked = sorted(mplus_runs, key=lambda r: r["keystone_level"], reverse=True)
    return (
        ranked[_MPLUS_SLOT_THRESHOLDS[-1] - 1]["keystone_level"]
        >= _MPLUS_REQUIREMENT_LEVEL
    )


def _active_linked_raiders(session: AsyncSession):
    return session.scalars(
        select(Raider)
        .where(
            Raider.is_active == True,  # noqa: E712
            Raider.discord_id.is_not(None),
        )
        .order_by(Raider.character_name)
    )


async def _vault_context(session: AsyncSession) -> dict:
    this_week = current_week_start()
    prev_week = this_week - datetime.timedelta(days=7)

    raiders = list(await _active_linked_raiders(session))
    vaults_by_raider_week = {
        (v.raider_id, v.week_start): v
        for v in await session.scalars(
            select(WeeklyVault).where(
                WeeklyVault.week_start.in_([this_week, prev_week])
            )
        )
    }

    rows = []
    for raider in raiders:
        current = vaults_by_raider_week.get((raider.id, this_week))
        previous = vaults_by_raider_week.get((raider.id, prev_week))
        rows.append(
            {
                "raider": raider,
                "current_raid": _raid_slot_cells(current.raid_kills or [])
                if current
                else _raid_slot_cells([]),
                "current_mplus": _mplus_slot_cells(current.mplus_runs or [])
                if current
                else _mplus_slot_cells([]),
                "previous_raid": _raid_slot_cells(previous.raid_kills or [])
                if previous
                else _raid_slot_cells([]),
                "previous_mplus": _mplus_slot_cells(previous.mplus_runs or [])
                if previous
                else _mplus_slot_cells([]),
                "meets_requirement": _meets_mplus_requirement(current.mplus_runs or [])
                if current
                else False,
            }
        )

    return {
        "vault_rows": rows,
        "vault_current_week": this_week,
        "vault_prev_week": prev_week,
    }


async def _resolve_vault_season(
    session: AsyncSession, requested: str | None
) -> tuple[list[str], str | None]:
    """Same "default to newest" idiom as web/season.py:resolve_season, sourced from
    `WeeklyVault.season` (stamped at sync time) rather than `Tier.season` directly, since a
    season with configured tiers but no vault data synced yet shouldn't show as a selectable,
    empty option here.
    """
    all_seasons = list(
        await session.scalars(
            select(WeeklyVault.season)
            .distinct()
            .where(WeeklyVault.season.is_not(None))
            .order_by(WeeklyVault.season)
        )
    )
    if not all_seasons:
        return [], None
    if requested is None or requested not in all_seasons:
        requested = all_seasons[-1]
    return all_seasons, requested


async def _vault_history_context(session: AsyncSession, season: str | None) -> dict:
    all_seasons, selected_season = await _resolve_vault_season(session, season)

    # Newest first -- an officer opening this page cares about recent weeks, and the sticky
    # raider/metric columns sit at the scroll container's left edge, so newest-first keeps the
    # most relevant data nearest to what's already anchored on screen.
    weeks_query = select(WeeklyVault.week_start).distinct()
    if selected_season is not None:
        weeks_query = weeks_query.where(WeeklyVault.season == selected_season)
    weeks = list(
        await session.scalars(weeks_query.order_by(WeeklyVault.week_start.desc()))
    )

    raiders = list(await _active_linked_raiders(session))
    vaults_query = select(WeeklyVault)
    if selected_season is not None:
        vaults_query = vaults_query.where(WeeklyVault.season == selected_season)
    vaults_by_raider_week = {
        (v.raider_id, v.week_start): v for v in await session.scalars(vaults_query)
    }

    rows = []
    for raider in raiders:
        raid_week_cells = []
        mplus_week_cells = []
        for week in weeks:
            vault = vaults_by_raider_week.get((raider.id, week))
            raid_week_cells.append(
                _raid_slot_cells(vault.raid_kills or [])
                if vault
                else _raid_slot_cells([])
            )
            mplus_week_cells.append(
                _mplus_slot_cells(vault.mplus_runs or [])
                if vault
                else _mplus_slot_cells([])
            )
        rows.append(
            {
                "raider": raider,
                "raid_week_cells": raid_week_cells,
                "mplus_week_cells": mplus_week_cells,
            }
        )

    return {
        "history_weeks": weeks,
        "history_rows": rows,
        "history_all_seasons": all_seasons,
        "history_selected_season": selected_season,
    }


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
    context.update(await _vault_context(session))
    return templates.TemplateResponse("checks/index.html", context)


@router.get("/vault/history", response_class=HTMLResponse)
async def vault_history(
    request: Request,
    season: str | None = None,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    context = {"request": request, "user": user}
    context.update(await _vault_history_context(session, season))
    return templates.TemplateResponse("checks/vault_history.html", context)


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
    _, vault_rows_updated = await sync_vault()
    return RedirectResponse(
        _ok(
            "/checks/",
            f"Synced {checked} raiders: {kills_added} new kills, "
            f"{mounts_updated} mount statuses updated, "
            f"{vault_rows_updated} vault rows updated.",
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
