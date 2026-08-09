import datetime
import json

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from shared.app_settings import get_app_settings
from shared.models import (
    Boss,
    Mount,
    MountStatus,
    Raider,
    RaiderGearSnapshot,
    Season,
    Tier,
    WeeklyVault,
)
from shared.vault import (
    MPLUS_SLOT_THRESHOLDS,
    OPTIONS_TARGET,
    RAID_SLOT_THRESHOLDS,
    WORLD_SLOT_THRESHOLDS,
    current_week_start,
    meets_mplus_requirement,
    world_activity_count,
)
from web.deps import get_session, require_officer
from web.season import resolve_season

# Mirrors base.html's `class_colors` Jinja global: duplicated here (not imported from a shared
# source) because that dict only exists as a Jinja template global, and this is the one spot in
# Python that needs it to render the vault table fragment outside a full page render (see
# vault_toggle/vault_history_toggle below), same reasoning as web/routers/settings.py:CLASS_COLORS.
CLASS_COLORS = {
    "Warrior": "#C79C6E",
    "Paladin": "#F58CBA",
    "Hunter": "#ABD473",
    "Rogue": "#FFF569",
    "Priest": "#FFFFFF",
    "Death Knight": "#C41E3A",
    "Shaman": "#0070DE",
    "Mage": "#69CCF0",
    "Warlock": "#9482C9",
    "Monk": "#00FF96",
    "Druid": "#FF7D0A",
    "Demon Hunter": "#A330C9",
    "Evoker": "#33937F",
}

# Real vault mechanics: N distinct bosses killed / M+ dungeons run this week unlocks each of the
# 3 reward slots, valued at the highest difficulty/keystone level among the kills/runs counted
# toward that slot. Thresholds live in shared/vault.py, shared with the reminder cog.
_RAID_SLOT_THRESHOLDS = RAID_SLOT_THRESHOLDS
_MPLUS_SLOT_THRESHOLDS = MPLUS_SLOT_THRESHOLDS
_DIFFICULTY_RANK = {"LFR": 0, "NORMAL": 1, "HEROIC": 2, "MYTHIC": 3}
# Raid slots aren't checked against a requirement: which bosses get killed is dictated by the
# roster/officers, not a raider's own choice, so there's nothing to hold an individual to there.

router = APIRouter(prefix="/checks", dependencies=[Depends(require_officer)])
templates = Jinja2Templates(directory="web/templates")


async def _kills_context(
    session: AsyncSession, expansion: str | None, season: str | None
) -> dict:
    all_seasons, season = await resolve_season(session, expansion, season)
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
            .where(Tier.season_id == season.id)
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
            .order_by(Mount.order.desc(), Mount.name)
        )
    )
    # A raider deactivated (e.g. dropped from wowaudit's tracked roster) keeps their historical
    # MountStatus rows rather than having them deleted, but the tracker should stop showing them
    # as still wanting/having a mount: same reasoning as kills' boss_data, which only ever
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


def _slot_cell(count: int, threshold: int, filled_text: str) -> dict:
    """One vault slot's cell: `filled_text` (e.g. "Heroic"/"+10") once `count` has reached
    `threshold`, a progress fraction (e.g. "4/6") once there's some progress but the slot isn't
    unlocked yet, or "-" with no progress at all.
    """
    if count >= threshold:
        return {"text": filled_text, "filled": True}
    if count:
        return {"text": f"{count}/{threshold}", "filled": False}
    return {"text": "-", "filled": False}


def _raid_slot_cells(raid_kills: list[dict]) -> list[dict]:
    # No partial-progress fraction here (unlike M+ below): which bosses get killed is dictated
    # by the roster/officers, not a raider's own choice, so there's nothing meaningful to show
    # short of the slot actually unlocking.
    ranked = sorted(
        raid_kills,
        key=lambda k: _DIFFICULTY_RANK.get(k["difficulty"], -1),
        reverse=True,
    )
    return [
        {"text": ranked[threshold - 1]["difficulty"].title(), "filled": True}
        if len(ranked) >= threshold
        else {"text": "-", "filled": False}
        for threshold in _RAID_SLOT_THRESHOLDS
    ]


def _mplus_slot_cells(mplus_runs: list[dict]) -> list[dict]:
    ranked = sorted(mplus_runs, key=lambda r: r["keystone_level"], reverse=True)
    return [
        _slot_cell(
            len(ranked),
            threshold,
            f"+{ranked[threshold - 1]['keystone_level']}"
            if len(ranked) >= threshold
            else "",
        )
        for threshold in _MPLUS_SLOT_THRESHOLDS
    ]


# Thresholds/counting logic live in shared/vault.py, shared with the reminder cog.
_WORLD_SLOT_THRESHOLDS = WORLD_SLOT_THRESHOLDS
_world_activity_count = world_activity_count


def _world_slot_cells(count: int) -> list[dict]:
    # No item-quality gradient to show once filled (unlike Raid's difficulty/M+'s keystone
    # level): every World activity source counts equally, so a filled slot just shows its own
    # threshold (e.g. "2", "4") rather than the raw total, which would otherwise show the same
    # number 2-3 times over (a raider with 5 activities reads "5 5 5/8" instead of "2 4 5/8").
    return [
        _slot_cell(count, threshold, str(threshold))
        for threshold in _WORLD_SLOT_THRESHOLDS
    ]


_OPTIONS_TARGET = OPTIONS_TARGET


def _options_cell(*slot_cell_groups: list[dict]) -> dict:
    filled = sum(1 for group in slot_cell_groups for cell in group if cell["filled"])
    if filled >= _OPTIONS_TARGET:
        return {"text": f"{_OPTIONS_TARGET}+", "filled": True}
    return {"text": str(filled), "filled": False}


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
    prev2_week = this_week - datetime.timedelta(days=14)
    weeks = [this_week, prev_week, prev2_week]

    raiders = list(await _active_linked_raiders(session))
    vaults_by_raider_week = {
        (v.raider_id, v.week_start): v
        for v in await session.scalars(
            select(WeeklyVault).where(WeeklyVault.week_start.in_(weeks))
        )
    }

    rows = []
    for raider in raiders:
        vaults = [vaults_by_raider_week.get((raider.id, week)) for week in weeks]
        raid_cells = [_raid_slot_cells(v.raid_kills or [] if v else []) for v in vaults]
        mplus_cells = [
            _mplus_slot_cells(v.mplus_runs or [] if v else []) for v in vaults
        ]
        world_cells = [
            _world_slot_cells(
                _world_activity_count(
                    v.world_clears if v else None,
                    v.prey_clears if v else None,
                    v.weekly_quest_clears if v else None,
                    v.haranir_clears if v else None,
                    v.abundance_clears if v else None,
                    v.fortify_clears if v else None,
                    v.special_assignment_clears if v else None,
                    v.stormarion_clears if v else None,
                )
            )
            for v in vaults
        ]
        current = vaults[0]
        rows.append(
            {
                "raider": raider,
                "current_raid": raid_cells[0],
                "current_mplus": mplus_cells[0],
                "current_world": world_cells[0],
                "previous_raid": raid_cells[1],
                "previous_mplus": mplus_cells[1],
                "previous_world": world_cells[1],
                "prev2_raid": raid_cells[2],
                "prev2_mplus": mplus_cells[2],
                "prev2_world": world_cells[2],
                "current_options": _options_cell(
                    raid_cells[0], mplus_cells[0], world_cells[0]
                ),
                "previous_options": _options_cell(
                    raid_cells[1], mplus_cells[1], world_cells[1]
                ),
                "prev2_options": _options_cell(
                    raid_cells[2], mplus_cells[2], world_cells[2]
                ),
                "meets_requirement": meets_mplus_requirement(current.mplus_runs or [])
                if current
                else False,
            }
        )

    return {
        "vault_rows": rows,
        "vault_current_week": this_week,
        "vault_prev_week": prev_week,
        "vault_prev2_week": prev2_week,
    }


async def _resolve_vault_season(
    session: AsyncSession,
    requested_expansion_slug: str | None,
    requested_season_slug: str | None,
) -> tuple[list[Season], Season | None]:
    """Same "default to newest" idiom as web/season.py:resolve_season, sourced from
    `WeeklyVault.season_id` (stamped at sync time) rather than `Tier.season_id` directly, since a
    season with configured tiers but no vault data synced yet shouldn't show as a selectable,
    empty option here.
    """
    all_seasons = list(
        await session.scalars(
            select(Season)
            .join(WeeklyVault, WeeklyVault.season_id == Season.id)
            .distinct()
            .order_by(Season.name)
            .options(selectinload(Season.expansion))
        )
    )
    if not all_seasons:
        return [], None
    season = None
    if requested_expansion_slug is not None and requested_season_slug is not None:
        season = next(
            (
                s
                for s in all_seasons
                if s.expansion.slug == requested_expansion_slug
                and s.slug == requested_season_slug
            ),
            None,
        )
    if season is None:
        season = all_seasons[-1]
    return all_seasons, season


async def _vault_history_context(
    session: AsyncSession, expansion: str | None, season: str | None
) -> dict:
    all_seasons, selected_season = await _resolve_vault_season(
        session, expansion, season
    )

    # Newest first: an officer opening this page cares about recent weeks, and the sticky
    # raider/metric columns sit at the scroll container's left edge, so newest-first keeps the
    # most relevant data nearest to what's already anchored on screen.
    weeks_query = select(WeeklyVault.week_start).distinct()
    if selected_season is not None:
        weeks_query = weeks_query.where(WeeklyVault.season_id == selected_season.id)
    weeks = list(
        await session.scalars(weeks_query.order_by(WeeklyVault.week_start.desc()))
    )

    raiders = list(await _active_linked_raiders(session))
    vaults_query = select(WeeklyVault)
    if selected_season is not None:
        vaults_query = vaults_query.where(WeeklyVault.season_id == selected_season.id)
    vaults_by_raider_week = {
        (v.raider_id, v.week_start): v for v in await session.scalars(vaults_query)
    }

    rows = []
    for raider in raiders:
        raid_week_cells = []
        mplus_week_cells = []
        world_week_cells = []
        options_week_cells = []
        for week in weeks:
            vault = vaults_by_raider_week.get((raider.id, week))
            raid_cells = _raid_slot_cells(vault.raid_kills or [] if vault else [])
            mplus_cells = _mplus_slot_cells(vault.mplus_runs or [] if vault else [])
            world_cells = _world_slot_cells(
                _world_activity_count(
                    vault.world_clears if vault else None,
                    vault.prey_clears if vault else None,
                    vault.weekly_quest_clears if vault else None,
                    vault.haranir_clears if vault else None,
                    vault.abundance_clears if vault else None,
                    vault.fortify_clears if vault else None,
                    vault.special_assignment_clears if vault else None,
                    vault.stormarion_clears if vault else None,
                )
            )
            raid_week_cells.append(raid_cells)
            mplus_week_cells.append(mplus_cells)
            world_week_cells.append(world_cells)
            options_week_cells.append(
                _options_cell(raid_cells, mplus_cells, world_cells)
            )
        rows.append(
            {
                "raider": raider,
                "raid_week_cells": raid_week_cells,
                "mplus_week_cells": mplus_week_cells,
                "world_week_cells": world_week_cells,
                "options_week_cells": options_week_cells,
            }
        )

    # Week 1 is whichever week is earliest in this season's synced data: no manual "pick where
    # the season started" step needed, since a season's first WeeklyVault row is, by definition,
    # its first tracked week. Resets automatically at a season boundary since `weeks` is already
    # scoped to `selected_season`. Shifted down by `preseason_weeks` (see Season above) when the
    # season's own Season row has both dates set, so a patch-launch week that predates the real
    # season start displays as Week 0 (or lower) rather than Week 1.
    preseason_weeks = 0
    if (
        selected_season is not None
        and selected_season.preseason_start_date
        and selected_season.season_start_date
    ):
        preseason_weeks = (
            selected_season.season_start_date - selected_season.preseason_start_date
        ).days // 7

    season_start = min(weeks) if weeks else None
    week_numbers = (
        {week: (week - season_start).days // 7 + 1 - preseason_weeks for week in weeks}
        if season_start
        else {}
    )

    return {
        "history_weeks": weeks,
        "history_week_numbers": week_numbers,
        "history_rows": rows,
        "history_all_seasons": all_seasons,
        "history_selected_season": selected_season,
    }


# ── Gear ──────────────────────────────────────────────────────────────────────

# z-score bands for a raider-week's average item level vs that week's roster mean: how far
# above/below "typical for the roster that week" a cell is, not an absolute ilvl gap, so the
# table reads the same regardless of how far into a season (and how high absolute ilvls run).
_GEAR_MILD_Z = 0.5
_GEAR_STRONG_Z = 1.5


async def _resolve_gear_season(
    session: AsyncSession,
    requested_expansion_slug: str | None,
    requested_season_slug: str | None,
) -> tuple[list[Season], Season | None]:
    """Same "default to newest" idiom as _resolve_vault_season, sourced from
    RaiderGearSnapshot.season_id (stamped at sync time) rather than Tier.season_id directly,
    since a season with configured tiers but no gear snapshots synced yet shouldn't be
    selectable here.
    """
    all_seasons = list(
        await session.scalars(
            select(Season)
            .join(RaiderGearSnapshot, RaiderGearSnapshot.season_id == Season.id)
            .distinct()
            .order_by(Season.name)
            .options(selectinload(Season.expansion))
        )
    )
    if not all_seasons:
        return [], None
    season = None
    if requested_expansion_slug is not None and requested_season_slug is not None:
        season = next(
            (
                s
                for s in all_seasons
                if s.expansion.slug == requested_expansion_slug
                and s.slug == requested_season_slug
            ),
            None,
        )
    if season is None:
        season = all_seasons[-1]
    return all_seasons, season


def _gear_week_start(snapshot_date: datetime.date) -> datetime.date:
    """Buckets a plain UTC calendar date (RaiderGearSnapshot.date) into its Great Vault week
    (Wed 6am London, shared/vault.py:current_week_start): noon UTC avoids any DST/day-boundary
    surprise when converting to London time for a date with no time-of-day of its own.
    """
    return current_week_start(
        datetime.datetime.combine(
            snapshot_date, datetime.time(12, 0), tzinfo=datetime.timezone.utc
        )
    )


def _gear_z_tint(z: float) -> str:
    if z >= _GEAR_STRONG_Z:
        return "above-strong"
    if z >= _GEAR_MILD_Z:
        return "above-mild"
    if z <= -_GEAR_STRONG_Z:
        return "below-strong"
    if z <= -_GEAR_MILD_Z:
        return "below-mild"
    return "neutral"


async def _gear_context(
    session: AsyncSession, gear_expansion: str | None, gear_season: str | None
) -> dict:
    all_seasons, selected_season = await _resolve_gear_season(
        session, gear_expansion, gear_season
    )
    empty = {
        "gear_all_seasons": all_seasons,
        "gear_selected_season": selected_season,
        "gear_weeks": [],
        "gear_rows": [],
        "gear_chart_json": "{}",
    }
    if selected_season is None:
        return empty

    raiders = list(await _active_linked_raiders(session))
    if not raiders:
        return empty

    snapshots = list(
        await session.scalars(
            select(RaiderGearSnapshot).where(
                RaiderGearSnapshot.season_id == selected_season.id,
                RaiderGearSnapshot.raider_id.in_([r.id for r in raiders]),
            )
        )
    )
    if not snapshots:
        return empty

    # raider_id -> week -> [ilvl, ilvl, ...] (usually one reading, more if refreshed mid-week)
    buckets: dict[int, dict[datetime.date, list[int]]] = {}
    for snap in snapshots:
        week = _gear_week_start(snap.date)
        buckets.setdefault(snap.raider_id, {}).setdefault(week, []).append(
            snap.equipped_item_level
        )

    # raider_id -> week -> average ilvl that week
    weekly_avg = {
        raider_id: {week: sum(vals) / len(vals) for week, vals in per_week.items()}
        for raider_id, per_week in buckets.items()
    }
    weeks = sorted({week for per_raider in weekly_avg.values() for week in per_raider})

    # week -> (mean, stdev) across raiders with a reading that week: the z-score baseline
    week_stats: dict[datetime.date, tuple[float, float]] = {}
    for week in weeks:
        values = [
            weekly_avg[r.id][week] for r in raiders if week in weekly_avg.get(r.id, {})
        ]
        mean = sum(values) / len(values)
        variance = sum((v - mean) ** 2 for v in values) / len(values)
        week_stats[week] = (mean, variance**0.5)

    rows = []
    for raider in raiders:
        raider_weekly = weekly_avg.get(raider.id)
        if not raider_weekly:
            continue
        cells = []
        for week in weeks:
            if week not in raider_weekly:
                cells.append(None)
                continue
            avg = raider_weekly[week]
            mean, stdev = week_stats[week]
            z = (avg - mean) / stdev if stdev else 0.0
            cells.append({"ilvl": f"{avg:.2f}", "tint": _gear_z_tint(z)})
        rows.append({"raider": raider, "cells": cells})

    # Alphabetical by name: an ilvl-descending sort only reads sensibly once several weeks of
    # history exist to separate raiders; with only a week or two of data most rows tie, so the
    # order looks arbitrary rather than meaningful.
    rows.sort(key=lambda row: row["raider"].character_name.lower())

    # Same order as `rows` (alphabetical), matching the table's row order.
    chart_data = {
        "weeks": [w.isoformat() for w in weeks],
        "raiders": [
            {
                "id": row["raider"].id,
                "name": row["raider"].character_name,
                "wow_class": row["raider"].wow_class,
                "values": [weekly_avg.get(row["raider"].id, {}).get(w) for w in weeks],
            }
            for row in rows
        ],
    }

    return {
        "gear_all_seasons": all_seasons,
        "gear_selected_season": selected_season,
        "gear_weeks": weeks,
        "gear_rows": rows,
        "gear_chart_json": json.dumps(chart_data),
    }


@router.get("/", response_class=HTMLResponse)
async def checks_index(
    request: Request,
    expansion: str | None = None,
    season: str | None = None,
    gear_expansion: str | None = None,
    gear_season: str | None = None,
    show_raid: bool = False,
    show_world: bool = False,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    app_settings = await get_app_settings(session)
    context = {
        "request": request,
        "user": user,
        "vault_show_raid": show_raid,
        "vault_show_world": show_world,
        "checks_synced_at": app_settings.checks_synced_at,
        # json.dumps, not the `tojson` Jinja filter: `tojson` is meant for embedding inside a
        # <script> tag and leaves its double quotes unescaped, which breaks out of an HTML
        # attribute the moment the JSON contains one (every key/value does). Plain json.dumps
        # goes through normal Jinja autoescaping instead, same as gear_chart_json below.
        "class_colors_json": json.dumps(CLASS_COLORS),
    }
    context.update(await _kills_context(session, expansion, season))
    context.update(await _mounts_context(session))
    context.update(await _vault_context(session))
    context.update(await _gear_context(session, gear_expansion, gear_season))
    return templates.TemplateResponse("checks/index.html", context)


@router.post("/vault/toggle", response_model=None)
async def vault_toggle(
    show_raid: bool = Form(False),
    show_world: bool = Form(False),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> JSONResponse:
    """Re-renders the Vault tab's table fragment for a new Raid/World toggle state: see
    web/templates/checks/_vault_table.html's `render_vault_table` macro. Backs the "Show Raid"/
    "Show World" form on `/checks/`'s Vault tab (data-fragment-target="#vault-table-wrapper");
    both checkboxes submit together in one request regardless of which one changed, so this
    always receives the full current toggle state rather than a single flag to flip.
    """
    context = await _vault_context(session)
    html = templates.get_template("checks/_vault_table.html").module.render_vault_table(
        context["vault_rows"],
        context["vault_current_week"],
        context["vault_prev_week"],
        context["vault_prev2_week"],
        show_raid,
        show_world,
        CLASS_COLORS,
    )
    return JSONResponse({"html": html})


@router.get("/vault/history", response_class=HTMLResponse)
async def vault_history(
    request: Request,
    expansion: str | None = None,
    season: str | None = None,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    context = {"request": request, "user": user}
    context.update(await _vault_history_context(session, expansion, season))
    return templates.TemplateResponse("checks/vault_history.html", context)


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
