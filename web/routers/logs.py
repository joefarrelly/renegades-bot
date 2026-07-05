import json
import statistics
from collections import defaultdict

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from bot.tracked_abilities import CONSISTENCY_KINDS, load_tracked_abilities
from bot.wcl_analysis import (
    active_debuffs_at,
    actors_from_player_details,
    avoidable_damage_hits,
    build_ability_icon_lookup,
    build_actor_lookup,
    build_debuff_intervals,
    build_hp_samples_by_actor,
    character_ability_timeline,
)
from bot.wcl_client import (
    fetch_fight_boss_actors,
    fetch_fight_phase_data,
    fetch_report_events,
    get_token,
)
from bot.wcl_positions import merge_position_samples, resolve_window_ms
from shared.models import (
    Boss,
    BossPositionWindow,
    Fight,
    FightAbilityUsage,
    FightPositionCapture,
    FightRawEvents,
    WarcraftLogsReport,
)
from web.deps import get_session, require_officer, require_super_admin

router = APIRouter(prefix="/logs", dependencies=[Depends(require_officer)])
templates = Jinja2Templates(directory="web/templates")

# A boss can accumulate 200+ ingested pulls over a tier (see FightRawEvents.damage_ability_names
# docstring) -- bound how many raid nights the consistency view pulls in one page load.
CONSISTENCY_MAX_NIGHTS = 15

# Consumables share one legend section (officers think of them as one "did they pop something"
# category, not three distinct cooldown types). Every other kind gets its own section, shown
# even when empty (e.g. "dps" before any dps cooldown has been configured in /setup/ yet) so the
# category is visibly ready to be filled in rather than silently absent.
CONSUMABLE_GROUP = {
    "healthstone": "consumables",
    "healing_potion": "consumables",
    "combat_potion": "consumables",
}
CONSISTENCY_GROUP_ORDER = (
    "defensive",
    "external",
    "raid",
    "healing",
    "dps",
    "consumables",
)


def _mmss(timestamp_ms: int) -> str:
    return f"{timestamp_ms // 60_000}:{(timestamp_ms // 1000) % 60:02d}"


def _consistency_axis_ticks(max_duration_ms: int) -> list[dict[str, object]]:
    """Shared mm:ss tick marks for the boss-consistency strip charts, spaced every 30s for
    short fights and every 60s for longer ones so the axis doesn't get crowded."""
    if max_duration_ms <= 0:
        return []
    step_ms = 30_000 if max_duration_ms <= 180_000 else 60_000
    ticks = []
    t = 0
    while t <= max_duration_ms:
        ticks.append(
            {
                "pct": round(100 * t / max_duration_ms, 2),
                "label": f"{t // 60_000}:{(t // 1000) % 60:02d}",
            }
        )
        t += step_ms
    return ticks


_GRIDLINE_STEP_MS = 30_000


def _consistency_gridlines(max_duration_ms: int) -> list[float]:
    """Unlabeled vertical reference lines every 30s, independent of the (coarser, for long
    fights) label spacing in _consistency_axis_ticks -- purely so zooming in far still has a
    fixed reference between icons, since the labels alone are too sparse to help at high zoom."""
    if max_duration_ms <= 0:
        return []
    steps = max_duration_ms // _GRIDLINE_STEP_MS
    return [
        round(100 * i * _GRIDLINE_STEP_MS / max_duration_ms, 2)
        for i in range(1, steps + 1)
    ]


def _consistency_stats(pulls: list[dict], abilities: list[dict]) -> list[dict]:
    """Per (player, ability): pulls attended, uses recorded, median use time, and the 25th-75th
    percentile ("middle half") window -- a compact numeric complement to the chart above it,
    computed from every recorded use (not just first-per-pull) so it describes exactly what the
    chart plots. Attendance (was this raider even in the pull, regardless of whether they used
    the ability) comes from each pull's `attendees` roster, not from the presence of a use --
    zero uses is a real, distinct outcome from not having attended at all.
    """
    ability_by_name = {a["name"]: a for a in abilities}
    class_by_player: dict[str, str | None] = {}
    attended: dict[tuple[str, str], int] = defaultdict(int)
    timestamps: dict[tuple[str, str], list[int]] = defaultdict(list)
    for pull in pulls:
        for player, wow_class in pull["attendees"].items():
            class_by_player.setdefault(player, wow_class)
            for ability in abilities:
                if ability["wow_class"] is None or ability["wow_class"] == wow_class:
                    attended[(player, ability["name"])] += 1
        for use in pull["uses"]:
            timestamps[(use["player"], use["ability"])].append(use["timestamp_ms"])

    stats = []
    for (player, ability), ts_list in timestamps.items():
        if ability not in ability_by_name:
            continue
        ts_list.sort()
        median_ms = round(statistics.median(ts_list))
        if len(ts_list) >= 4:
            q1, _, q3 = statistics.quantiles(ts_list, n=4)
        else:
            q1, q3 = ts_list[0], ts_list[-1]
        stats.append(
            {
                "player": player,
                "class": class_by_player.get(player),
                "ability": ability,
                "uses": len(ts_list),
                "pulls_attended": attended[(player, ability)],
                "median": _mmss(median_ms),
                "window": f"{_mmss(round(q1))}-{_mmss(round(q3))}",
            }
        )
    stats.sort(key=lambda s: (s["player"], s["ability"]))
    return stats


async def _boss_consistency_context(
    boss_name: str, difficulty: str, session: AsyncSession
) -> dict:
    """Ability-usage timing for every raider across every ingested pull of one boss+difficulty,
    most-recent raid night first. Reads only the lean, precomputed `FightAbilityUsage.usage`
    (kept in sync nightly and on any TrackedAbility edit by bot/wcl_reanalyze.py) plus
    `FightRawEvents.player_details` for roster/attendance -- never `FightRawEvents.casts` or the
    much larger `Fight.analysis`, since this page needs to page through every pull of a boss at
    once (confirmed against real data: loading raw casts for a 234-pull boss took 3-4s; loading
    Fight.analysis for the same set, dominated by per-death timelines this view doesn't need,
    took ~1.5s on its own).
    """
    night_rows = await session.execute(
        select(WarcraftLogsReport.id, WarcraftLogsReport.start_time)
        .join(Fight, Fight.report_id == WarcraftLogsReport.id)
        .where(
            func.lower(Fight.boss_name) == boss_name.lower(),
            Fight.difficulty == difficulty,
            WarcraftLogsReport.ignored.is_(False),
        )
        .distinct()
        .order_by(WarcraftLogsReport.start_time.desc())
        .limit(CONSISTENCY_MAX_NIGHTS)
    )
    report_ids = [r[0] for r in night_rows]
    empty: dict = {"pulls_included": 0}
    if not report_ids:
        return empty

    fight_rows = await session.execute(
        select(
            Fight.id,
            Fight.pull_number,
            Fight.duration_ms,
            Fight.kill,
            FightAbilityUsage.usage,
            FightRawEvents.player_details,
            WarcraftLogsReport.id,
            WarcraftLogsReport.title,
            WarcraftLogsReport.start_time,
        )
        .join(FightRawEvents, FightRawEvents.fight_id == Fight.id)
        .outerjoin(FightAbilityUsage, FightAbilityUsage.fight_id == Fight.id)
        .join(WarcraftLogsReport, WarcraftLogsReport.id == Fight.report_id)
        .where(
            func.lower(Fight.boss_name) == boss_name.lower(),
            Fight.difficulty == difficulty,
            Fight.report_id.in_(report_ids),
        )
        .order_by(WarcraftLogsReport.start_time.desc(), Fight.pull_number.desc())
    )
    fight_rows = list(fight_rows)
    if not fight_rows:
        return empty

    max_duration_ms = max(row[2] for row in fight_rows)

    pulls = []
    previous_report_id = None
    for row in fight_rows:
        duration_ms, usage = row[2], row[4] or []
        attendees = {
            info["name"]: info["class"]
            for info in build_actor_lookup(actors_from_player_details(row[5])).values()
        }
        pulls.append(
            {
                "report_id": row[6],
                "report_title": row[7],
                "report_date": row[8],
                "pull_number": row[1],
                "duration_ms": duration_ms,
                "kill": row[3],
                "is_new_night": row[6] != previous_report_id,
                "alive_pct": round(100 * duration_ms / max_duration_ms, 2)
                if max_duration_ms
                else 100,
                "attendees": attendees,
                "uses": [
                    {
                        "player": entry["player"],
                        "class": entry["class"],
                        "ability": entry["name"],
                        "icon": entry["icon"],
                        "ability_id": entry["ability_id"],
                        "timestamp_ms": entry["timestamp_ms"],
                        "pct": round(100 * entry["timestamp_ms"] / max_duration_ms, 2)
                        if max_duration_ms
                        else 0,
                    }
                    for entry in usage
                ],
            }
        )
        previous_report_id = row[6]

    tracked_abilities = await load_tracked_abilities(session)
    abilities = sorted(
        (a for a in tracked_abilities if a["kind"] in CONSISTENCY_KINDS),
        key=lambda a: (CONSISTENCY_KINDS.index(a["kind"]), a["name"]),
    )
    abilities_by_group: dict[str, list] = defaultdict(list)
    for a in abilities:
        abilities_by_group[CONSUMABLE_GROUP.get(a["kind"], a["kind"])].append(a)
    # Every group is shown, even empty (e.g. "dps" before any dps cooldown has been added in
    # /setup/), so the category is visibly ready to be filled in rather than silently absent.
    ability_groups = [
        {"kind": group_key, "abilities": abilities_by_group[group_key]}
        for group_key in CONSISTENCY_GROUP_ORDER
    ]

    return {
        "pulls_included": len(fight_rows),
        "nights_included": len(report_ids),
        "max_duration_ms": max_duration_ms,
        "axis_ticks": _consistency_axis_ticks(max_duration_ms),
        "gridlines": _consistency_gridlines(max_duration_ms),
        "ability_groups": ability_groups,
        "pulls": pulls,
        "stats": _consistency_stats(pulls, abilities),
    }


async def _fight_view_context(fight: Fight, session: AsyncSession) -> dict:
    """Roster, per-character ability timelines, avoidable-damage hits, and heal-absorb-debuff
    context for the Player tab and the Overview tab's avoidable-damage/potion-usage sections.
    Computed live per request rather than stored on Fight.analysis -- see
    bot/wcl_analysis.py:character_ability_timeline/avoidable_damage_hits for why.
    """
    raw = fight.raw_events
    if raw is None:
        return {
            "roster": [],
            "avoidable_hits": [],
            "character_data": {},
            "potion_usage": [],
            "position_windows": [],
        }

    actors = actors_from_player_details(raw.player_details)
    actor_lookup = build_actor_lookup(actors)
    name_to_id = {info["name"]: actor_id for actor_id, info in actor_lookup.items()}
    roster = sorted(
        (
            {"id": actor_id, "name": info["name"], "class": info["class"]}
            for actor_id, info in actor_lookup.items()
        ),
        key=lambda a: a["name"],
    )

    tracked_abilities = await load_tracked_abilities(session)

    # Fight.boss_name is a plain string captured from WCL at ingest time, with no FK to Boss --
    # matched case-insensitively as a best effort.
    boss = await session.scalar(
        select(Boss)
        .where(func.lower(Boss.name) == fight.boss_name.lower())
        .options(
            selectinload(Boss.flagged_abilities), selectinload(Boss.position_windows)
        )
    )
    flagged = boss.flagged_abilities if boss else []
    position_windows = boss.position_windows if boss else []
    avoidable_names = {a.name for a in flagged if a.kind == "avoidable_damage"}
    heal_absorb_names = {a.name for a in flagged if a.kind == "heal_absorb"}
    avoidable_hits = avoidable_damage_hits(
        raw.damage_taken, actor_lookup, avoidable_names
    )

    deaths_by_player = {d["player"]: d for d in fight.analysis.get("deaths", [])}
    hp_samples_by_actor = build_hp_samples_by_actor(raw.damage_taken, raw.healing)
    debuff_intervals = build_debuff_intervals(raw.debuffs)
    ability_icon_lookup = build_ability_icon_lookup(
        raw.casts, raw.buffs, raw.damage_taken, raw.healing, raw.debuffs
    )

    # fight.analysis["potion_usage"] is stored (computed at ingest/reanalyze) and doesn't know
    # about BossFlaggedAbility config, which can change after ingest -- augment live here rather
    # than baking it into the stored analysis, same reasoning as avoidable_hits above.
    potion_usage = [
        {
            **p,
            "active_debuffs": active_debuffs_at(
                debuff_intervals,
                ability_icon_lookup,
                name_to_id[p["player"]],
                p["timestamp_ms"],
                heal_absorb_names,
            )
            if p["player"] in name_to_id
            else [],
        }
        for p in fight.analysis.get("potion_usage", [])
    ]

    character_data = {}
    for actor_id, info in actor_lookup.items():
        character_data[actor_id] = {
            "timeline": character_ability_timeline(
                raw.casts,
                actor_id,
                info["class"],
                tracked_abilities,
                hp_samples_by_actor.get(actor_id, ([], [])),
                debuff_intervals,
                ability_icon_lookup,
                heal_absorb_names,
            ),
            "avoidable_hits": [
                h for h in avoidable_hits if h["player"] == info["name"]
            ],
            "death": deaths_by_player.get(info["name"]),
        }

    return {
        "roster": roster,
        "avoidable_hits": avoidable_hits,
        "character_data": character_data,
        "potion_usage": potion_usage,
        "position_windows": position_windows,
    }


@router.get("/", response_class=HTMLResponse)
async def logs_index(
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    reports = list(
        await session.scalars(
            select(WarcraftLogsReport)
            .where(WarcraftLogsReport.ignored.is_(False))
            .order_by(WarcraftLogsReport.start_time.desc())
        )
    )
    return templates.TemplateResponse(
        "logs/index.html", {"request": request, "user": user, "reports": reports}
    )


@router.get("/bosses", response_class=HTMLResponse)
async def bosses_index(
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    rows = await session.execute(
        select(
            Fight.boss_name,
            Fight.difficulty,
            func.count(Fight.id),
            func.max(WarcraftLogsReport.start_time),
        )
        .join(WarcraftLogsReport, Fight.report_id == WarcraftLogsReport.id)
        .where(WarcraftLogsReport.ignored.is_(False))
        .group_by(Fight.boss_name, Fight.difficulty)
        .order_by(func.max(WarcraftLogsReport.start_time).desc())
    )
    bosses = [
        {
            "boss_name": r[0],
            "difficulty": r[1],
            "pull_count": r[2],
            "last_seen": r[3],
        }
        for r in rows
    ]
    return templates.TemplateResponse(
        "logs/bosses.html", {"request": request, "user": user, "bosses": bosses}
    )


@router.get("/bosses/{boss_name}/{difficulty}", response_class=HTMLResponse)
async def boss_consistency(
    request: Request,
    boss_name: str,
    difficulty: str,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    context = await _boss_consistency_context(boss_name, difficulty, session)
    if context["pulls_included"] == 0:
        raise HTTPException(
            status_code=404, detail="No pulls ingested for this boss/difficulty"
        )
    return templates.TemplateResponse(
        "logs/boss_consistency.html",
        {
            "request": request,
            "user": user,
            "boss_name": boss_name,
            "difficulty": difficulty,
            **context,
        },
    )


@router.get("/{report_id}/latest", response_class=HTMLResponse)
async def latest_pull(
    request: Request,
    report_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    """Renders this report's most recently ingested pull at a fixed URL (rather than
    redirecting to /fights/{pull_number}) so refreshing the same page during raid always
    shows whatever's newest, instead of getting stuck on the pull that was latest when the
    link was first clicked.
    """
    fight = await session.scalar(
        select(Fight)
        .where(Fight.report_id == report_id)
        .options(selectinload(Fight.raw_events))
        .order_by(Fight.pull_number.desc())
        .limit(1)
    )
    if fight is None:
        raise HTTPException(status_code=404, detail="No pulls ingested yet")
    return templates.TemplateResponse(
        "logs/fight.html",
        {
            "request": request,
            "user": user,
            "fight": fight,
            "latest_pull_number": fight.pull_number,
            **(await _fight_view_context(fight, session)),
        },
    )


@router.get("/{report_id}/latest-pull-id")
async def latest_pull_id(
    report_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> dict:
    """Cheap poll target for the browser toast: just the highest pull_number ingested so far."""
    pull_number = await session.scalar(
        select(func.max(Fight.pull_number)).where(Fight.report_id == report_id)
    )
    return {"pull_number": pull_number}


@router.get("/{report_id}", response_class=HTMLResponse)
async def report_detail(
    request: Request,
    report_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    report = await session.scalar(
        select(WarcraftLogsReport)
        .where(WarcraftLogsReport.id == report_id)
        .options(selectinload(WarcraftLogsReport.fights))
    )
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")
    fights = sorted(report.fights, key=lambda f: f.pull_number)
    return templates.TemplateResponse(
        "logs/report.html",
        {"request": request, "user": user, "report": report, "fights": fights},
    )


@router.post("/{report_id}/delete")
async def delete_report(
    report_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_super_admin),
) -> RedirectResponse:
    report = await session.get(WarcraftLogsReport, report_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")
    fight_ids = list(
        await session.scalars(select(Fight.id).where(Fight.report_id == report_id))
    )
    await session.execute(
        delete(FightRawEvents).where(FightRawEvents.fight_id.in_(fight_ids))
    )
    await session.execute(delete(Fight).where(Fight.report_id == report_id))
    # Marked ignored rather than deleted outright: the report still exists on WCL, so a hard
    # delete would just have the next raid-night poll re-ingest it from scratch.
    report.ignored = True
    await session.commit()
    return RedirectResponse("/logs/", status_code=303)


@router.get("/{report_id}/fights/{pull_number}", response_class=HTMLResponse)
async def fight_detail(
    request: Request,
    report_id: int,
    pull_number: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    fight = await session.scalar(
        select(Fight)
        .where(Fight.pull_number == pull_number, Fight.report_id == report_id)
        .options(selectinload(Fight.raw_events))
    )
    if fight is None:
        raise HTTPException(status_code=404, detail="Fight not found")
    latest_pull_number = await session.scalar(
        select(func.max(Fight.pull_number)).where(Fight.report_id == report_id)
    )
    return templates.TemplateResponse(
        "logs/fight.html",
        {
            "request": request,
            "user": user,
            "fight": fight,
            "latest_pull_number": latest_pull_number,
            **(await _fight_view_context(fight, session)),
        },
    )


async def _capture_position_window(
    fight: Fight, window: BossPositionWindow
) -> FightPositionCapture | None:
    """Fetches and caches player position samples for one (fight, window) pair from the live
    WCL API, called lazily the first time an officer opens this window's playback for this pull
    (see fight_positions below) -- returns None if the pull never reached the configured phase.

    Calls bot.wcl_client directly rather than going through the bot process: web already imports
    other bot.* modules (bot.tracked_abilities, bot.wcl_reanalyze) and both containers share the
    same .env, so the WCL credentials are already available here.

    Passes window.bounding_box through to merge_position_samples so an already-calibrated window
    normalizes against the same fixed coordinate frame on every pull; the caller is responsible
    for persisting window.bounding_box the first time it comes back set (see fight_positions).
    """
    token = await get_token()
    async with httpx.AsyncClient() as client:
        phase_data = await fetch_fight_phase_data(
            client, token, fight.report.report_code, fight.wcl_fight_id
        )
        if phase_data is None or not phase_data["phaseTransitions"]:
            return None
        resolved = resolve_window_ms(
            phase_data["phaseTransitions"],
            window.start_phase_id,
            window.start_offset_ms,
            window.end_phase_id,
            window.end_offset_ms,
        )
        if resolved is None:
            return None
        start_abs, end_abs = resolved
        # WCL's first phase transition always starts at the fight's own startTime (confirmed
        # against the live API), so it doubles as the fight-start reference needed to store
        # samples relative-to-fight-start, matching every other stored timestamp in this app.
        fight_start_abs = phase_data["phaseTransitions"][0]["startTime"]

        damage_events = await fetch_report_events(
            client,
            token,
            fight.report.report_code,
            "DamageTaken",
            start_abs,
            end_abs,
            include_resources=True,
        )
        healing_events = await fetch_report_events(
            client,
            token,
            fight.report.report_code,
            "Healing",
            start_abs,
            end_abs,
            include_resources=True,
        )
        boss_actors = await fetch_fight_boss_actors(
            client, token, fight.report.report_code, fight.wcl_fight_id
        )
        boss_damage_events = (
            await fetch_report_events(
                client,
                token,
                fight.report.report_code,
                "DamageDone",
                start_abs,
                end_abs,
                include_resources=True,
            )
            if boss_actors
            else []
        )

    boss_ids = {a["id"] for a in boss_actors}
    damage_events = [e for e in damage_events if e.get("fight") == fight.wcl_fight_id]
    healing_events = [e for e in healing_events if e.get("fight") == fight.wcl_fight_id]
    boss_damage_events = [
        e
        for e in boss_damage_events
        if e.get("fight") == fight.wcl_fight_id and e.get("targetID") in boss_ids
    ]

    actors = actors_from_player_details(fight.raw_events.player_details)
    actor_lookup = build_actor_lookup(actors)
    actor_lookup.update(
        {a["id"]: {"name": a["name"], "class": "Boss"} for a in boss_actors}
    )
    samples, bounding_box = merge_position_samples(
        damage_events,
        healing_events,
        actor_lookup,
        fight_start_abs,
        boss_damage_events,
        fixed_bounding_box=window.bounding_box,
    )

    return FightPositionCapture(
        fight_id=fight.id,
        window_id=window.id,
        start_ms=start_abs - fight_start_abs,
        end_ms=end_abs - fight_start_abs,
        bounding_box=bounding_box,
        samples=samples,
    )


@router.get(
    "/{report_id}/fights/{pull_number}/positions/{window_id}",
    response_class=HTMLResponse,
)
async def fight_positions(
    request: Request,
    report_id: int,
    pull_number: int,
    window_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    fight = await session.scalar(
        select(Fight)
        .where(Fight.pull_number == pull_number, Fight.report_id == report_id)
        .options(selectinload(Fight.raw_events), selectinload(Fight.report))
    )
    if fight is None:
        raise HTTPException(status_code=404, detail="Fight not found")
    window = await session.scalar(
        select(BossPositionWindow)
        .where(BossPositionWindow.id == window_id)
        .options(selectinload(BossPositionWindow.map_image))
    )
    if window is None:
        raise HTTPException(status_code=404, detail="Position window not found")

    capture = await session.scalar(
        select(FightPositionCapture).where(
            FightPositionCapture.fight_id == fight.id,
            FightPositionCapture.window_id == window_id,
        )
    )
    if capture is None:
        capture = await _capture_position_window(fight, window)
        if capture is not None:
            session.add(capture)
            if window.bounding_box is None:
                window.bounding_box = capture.bounding_box
            await session.commit()

    return templates.TemplateResponse(
        "logs/_positions.html",
        {
            "request": request,
            "user": user,
            "window": window,
            "capture": capture,
            "samples_json": json.dumps(capture.samples) if capture else None,
        },
    )
