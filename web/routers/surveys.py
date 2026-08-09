"""/surveys/ -- end-of-tier survey responses (open to any officer), season-filtered.

Responses themselves are submitted from Discord via `/post_season_survey`'s persistent embed (see
bot/cogs/apply.py); this page is read/edit only. Two tabs: Responses (a table with expandable
rows) and Planning (role breakdown, flexers, class/armor/token stats, and a "Not yet responded"
chip list of active, Discord-linked raiders whose `discord_id` isn't among the submitted
surveys). Per-row actions are Edit (class/role/off-specs only) and Delete.
"""

from collections import Counter

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.class_data import ARMOR_TYPE, TIER_TOKEN
from shared.models import Raider, SeasonSurvey
from web.deps import get_session, require_officer
from web.season import resolve_season

router = APIRouter(prefix="/surveys", dependencies=[Depends(require_officer)])

WOW_CLASSES = [
    "Death Knight",
    "Demon Hunter",
    "Druid",
    "Evoker",
    "Hunter",
    "Mage",
    "Monk",
    "Paladin",
    "Priest",
    "Rogue",
    "Shaman",
    "Warlock",
    "Warrior",
]
ROLES = ["Tank", "Healer", "Ranged DPS", "Melee DPS"]


class SurveyEdit(BaseModel):
    wow_class: str
    role: str
    off_specs: str | None = None


templates = Jinja2Templates(directory="web/templates")


@router.get("/", response_class=HTMLResponse)
async def applications_index(
    request: Request,
    expansion: str | None = None,
    season: str | None = None,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    all_seasons, season = await resolve_season(session, expansion, season)

    query = select(SeasonSurvey).order_by(SeasonSurvey.submitted_at.desc())
    if season is not None:
        query = query.where(SeasonSurvey.season_id == season.id)
    surveys = list(await session.scalars(query))

    by_role: dict[str, list[SeasonSurvey]] = {
        "Tank": [],
        "Healer": [],
        "Ranged DPS": [],
        "Melee DPS": [],
    }
    for s in surveys:
        if s.role in by_role:
            by_role[s.role].append(s)

    all_classes = [
        "Death Knight",
        "Demon Hunter",
        "Druid",
        "Evoker",
        "Hunter",
        "Mage",
        "Monk",
        "Paladin",
        "Priest",
        "Rogue",
        "Shaman",
        "Warlock",
        "Warrior",
    ]
    raw_counts: Counter = Counter(s.wow_class for s in surveys)
    class_counts = {cls: raw_counts.get(cls, 0) for cls in all_classes}
    armor_counts = {
        k: Counter(ARMOR_TYPE.get(s.wow_class) for s in surveys)[k]
        for k in ("Cloth", "Leather", "Mail", "Plate")
    }
    token_counts = {
        k: Counter(TIER_TOKEN.get(s.wow_class) for s in surveys)[k]
        for k in ("Dreadful", "Mystic", "Venerated", "Zenith")
    }

    composition = {
        "Tanks": len(by_role["Tank"]),
        "Healers": len(by_role["Healer"]),
        "Ranged": len(by_role["Ranged DPS"]),
        "Melee": len(by_role["Melee DPS"]),
        "Total": len(surveys),
    }

    flex_role_order = ["Tank", "Healer", "Melee DPS", "Ranged DPS"]
    flex_rows = []
    for s in surveys:
        if not s.off_specs:
            continue
        for flex_role in s.off_specs.split(", "):
            flex_role = flex_role.strip()
            if flex_role:
                flex_rows.append({"survey": s, "flex_role": flex_role})
    flex_rows.sort(
        key=lambda x: (
            flex_role_order.index(x["flex_role"])
            if x["flex_role"] in flex_role_order
            else 99
        )
    )

    responded_discord_ids = {s.discord_id for s in surveys}
    active_raiders = list(
        await session.scalars(
            select(Raider)
            .where(Raider.is_active.is_(True), Raider.discord_id.is_not(None))
            .order_by(Raider.character_name)
        )
    )
    not_responded = [
        r for r in active_raiders if r.discord_id not in responded_discord_ids
    ]

    return templates.TemplateResponse(
        "surveys/index.html",
        {
            "request": request,
            "user": user,
            "surveys": surveys,
            "by_role": by_role,
            "class_counts": class_counts,
            "armor_counts": armor_counts,
            "token_counts": token_counts,
            "composition": composition,
            "flex_rows": flex_rows,
            "wow_classes": WOW_CLASSES,
            "roles": ROLES,
            "not_responded": not_responded,
            "all_seasons": all_seasons,
            "current_season": season,
        },
    )


@router.patch("/{survey_id}")
async def edit_survey(
    survey_id: int,
    body: SurveyEdit,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> Response:
    if body.wow_class not in WOW_CLASSES:
        raise HTTPException(status_code=422, detail="Invalid class")
    if body.role not in ROLES:
        raise HTTPException(status_code=422, detail="Invalid role")
    survey = await session.get(SeasonSurvey, survey_id)
    if survey is None:
        raise HTTPException(status_code=404, detail="Survey not found")
    survey.wow_class = body.wow_class
    survey.role = body.role
    survey.off_specs = body.off_specs or None
    await session.commit()
    return Response(status_code=204)


@router.delete("/{survey_id}")
async def delete_survey(
    survey_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> Response:
    survey = await session.get(SeasonSurvey, survey_id)
    if survey is None:
        raise HTTPException(status_code=404, detail="Survey not found")
    await session.delete(survey)
    await session.commit()
    return Response(status_code=204)
