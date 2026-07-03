from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from bot.tracked_abilities import load_tracked_abilities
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
from shared.models import Boss, Fight, FightRawEvents, WarcraftLogsReport
from web.deps import get_session, require_officer, require_super_admin

router = APIRouter(prefix="/logs", dependencies=[Depends(require_officer)])
templates = Jinja2Templates(directory="web/templates")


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
        .options(selectinload(Boss.flagged_abilities))
    )
    flagged = boss.flagged_abilities if boss else []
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
