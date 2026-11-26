"""/surveys/ -- end-of-tier survey responses (open to any officer), season-filtered.

Responses themselves are submitted from Discord via `/post_season_survey`'s persistent embed (see
bot/cogs/apply.py); this page is read/edit only. Two tabs: Responses (a table with expandable
rows) and Planning (role breakdown, flexers, class/armor/token stats, and a "Not yet responded"
chip list of active, Discord-linked raiders whose `discord_id` isn't among the submitted
surveys). Per-row actions are Edit (class/role/off-specs only) and Delete.

A third tab, Questions, edits what the survey asks: the posted embed's title/text
(AppSetting.survey_embed_*) and the custom SurveyQuestion set (add, edit, reorder, delete). Its
forms all fragment-swap `#survey-questions` (surveys/_questions.html), returning a toast-only
error with no `html` on a validation failure so the officer's typed input is left in place.
Responses' per-question columns follow the current question labels, matched against each
response's label snapshot, so they only refresh on a full page load.
"""

from collections import Counter

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.class_data import ARMOR_TYPE, TIER_TOKEN
from shared.app_settings import get_app_settings
from shared.models import Raider, SeasonSurvey, SurveyQuestion
from shared.survey import (
    MAX_CUSTOM_QUESTIONS,
    MAX_EMBED_DESCRIPTION_LENGTH,
    MAX_EMBED_TITLE_LENGTH,
    MAX_LABEL_LENGTH,
    MAX_PLACEHOLDER_LENGTH,
)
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

    raw_counts: Counter = Counter(s.wow_class for s in surveys)
    class_counts = {cls: raw_counts.get(cls, 0) for cls in WOW_CLASSES}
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
    answers_by_survey = {
        s.id: {a["question"]: a["answer"] for a in s.answers} for s in surveys
    }

    return templates.TemplateResponse(
        request,
        "surveys/index.html",
        {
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
            "questions": await _load_questions(session),
            "answers_by_survey": answers_by_survey,
            "app_settings": await get_app_settings(session),
            "max_questions": MAX_CUSTOM_QUESTIONS,
        },
    )


async def _load_questions(session: AsyncSession) -> list[SurveyQuestion]:
    result = await session.scalars(
        select(SurveyQuestion).order_by(SurveyQuestion.sort_order)
    )
    return list(result)


async def _questions_pane(session: AsyncSession, toast: str) -> JSONResponse:
    html = templates.get_template("surveys/_questions.html").module.render_questions(
        await get_app_settings(session),
        await _load_questions(session),
        MAX_CUSTOM_QUESTIONS,
    )
    return JSONResponse({"html": str(html), "toast": toast, "toast_type": "success"})


def _error(message: str) -> JSONResponse:
    return JSONResponse({"toast": message, "toast_type": "error"})


def _question_error(label: str, placeholder: str) -> str | None:
    if not label:
        return "The question needs some text."
    if len(label) > MAX_LABEL_LENGTH:
        return f"Discord caps question text at {MAX_LABEL_LENGTH} characters."
    if len(placeholder) > MAX_PLACEHOLDER_LENGTH:
        return f"Discord caps placeholder text at {MAX_PLACEHOLDER_LENGTH} characters."
    return None


@router.post("/embed")
async def update_embed(
    title: str = Form(""),
    description: str = Form(""),
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    title, description = title.strip(), description.strip()
    if not title or not description:
        return _error("The embed needs both a title and some text.")
    if len(title) > MAX_EMBED_TITLE_LENGTH:
        return _error(
            f"Discord caps embed titles at {MAX_EMBED_TITLE_LENGTH} characters."
        )
    if len(description) > MAX_EMBED_DESCRIPTION_LENGTH:
        return _error(
            f"Discord caps embed text at {MAX_EMBED_DESCRIPTION_LENGTH} characters."
        )
    app_settings = await get_app_settings(session)
    app_settings.survey_embed_title = title
    app_settings.survey_embed_description = description
    await session.commit()
    return await _questions_pane(
        session, "Embed saved. Applies to the next /post_season_survey."
    )


@router.post("/questions")
async def add_question(
    label: str = Form(""),
    placeholder: str = Form(""),
    long: bool = Form(False),
    required: bool = Form(False),
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    label, placeholder = label.strip(), placeholder.strip()
    if error := _question_error(label, placeholder):
        return _error(error)
    questions = await _load_questions(session)
    if len(questions) >= MAX_CUSTOM_QUESTIONS:
        return _error(
            f"Discord's form only fits {MAX_CUSTOM_QUESTIONS} questions plus the name field."
        )
    session.add(
        SurveyQuestion(
            sort_order=max((q.sort_order for q in questions), default=0) + 1,
            label=label,
            placeholder=placeholder or None,
            long=long,
            required=required,
        )
    )
    await session.commit()
    return await _questions_pane(session, "Question added.")


async def _get_question(session: AsyncSession, question_id: int) -> SurveyQuestion:
    question = await session.get(SurveyQuestion, question_id)
    if question is None:
        raise HTTPException(status_code=404, detail="Question not found")
    return question


@router.post("/questions/{question_id}")
async def edit_question(
    question_id: int,
    label: str = Form(""),
    placeholder: str = Form(""),
    long: bool = Form(False),
    required: bool = Form(False),
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    label, placeholder = label.strip(), placeholder.strip()
    if error := _question_error(label, placeholder):
        return _error(error)
    question = await _get_question(session, question_id)
    question.label = label
    question.placeholder = placeholder or None
    question.long = long
    question.required = required
    await session.commit()
    return await _questions_pane(session, "Question saved.")


@router.post("/questions/{question_id}/move")
async def move_question(
    question_id: int,
    direction: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    """Swap a question with its neighbour (`direction` "up" or "down"), renumbering every
    question's sort_order 1..n so gaps left by deletes can't make a swap a no-op.
    """
    if direction not in ("up", "down"):
        raise HTTPException(status_code=422, detail="direction must be up or down")
    questions = await _load_questions(session)
    index = next((i for i, q in enumerate(questions) if q.id == question_id), None)
    if index is None:
        raise HTTPException(status_code=404, detail="Question not found")
    other = index - 1 if direction == "up" else index + 1
    if 0 <= other < len(questions):
        questions[index], questions[other] = questions[other], questions[index]
    for order, question in enumerate(questions, start=1):
        question.sort_order = order
    await session.commit()
    return await _questions_pane(session, "Order saved.")


@router.post("/questions/{question_id}/delete")
async def delete_question(
    question_id: int, session: AsyncSession = Depends(get_session)
) -> JSONResponse:
    await session.delete(await _get_question(session, question_id))
    await session.commit()
    return await _questions_pane(
        session, "Question deleted. Past answers to it are kept."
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
