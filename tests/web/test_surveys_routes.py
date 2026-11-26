"""Tests for /surveys/' Questions tab (web/routers/surveys.py) and the Responses table's
per-question columns.

Real FastAPI app against the shared dev Postgres (rolled-back `session` fixture), auth deps
overridden. Each test starts from an empty SurveyQuestion table (deleted inside the rolled-back
transaction), since the 0140 migration seeds two questions into the real one.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.app_settings import get_app_settings
from shared.models import SeasonSurvey, SurveyQuestion
from shared.season_resolution import current_season
from shared.survey import MAX_CUSTOM_QUESTIONS
from web.deps import get_session, require_officer
from web.main import app


@asynccontextmanager
async def _client(session: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    fake_user = {
        "email": "officer@example.com",
        "name": "Officer",
        "is_super_admin": False,
    }
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[require_officer] = lambda: fake_user
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def empty(session: AsyncSession) -> AsyncSession:
    await session.execute(delete(SurveyQuestion))
    await session.commit()
    return session


async def _questions(session: AsyncSession) -> list[SurveyQuestion]:
    session.expire_all()
    result = await session.scalars(
        select(SurveyQuestion).order_by(SurveyQuestion.sort_order)
    )
    return list(result)


async def _add(session: AsyncSession, label: str, sort_order: int) -> SurveyQuestion:
    question = SurveyQuestion(
        sort_order=sort_order, label=label, long=False, required=False
    )
    session.add(question)
    await session.commit()
    return question


@pytest.mark.asyncio
async def test_add_question_renders_fragment_with_flags(empty: AsyncSession) -> None:
    async with _client(empty) as client:
        res = await client.post(
            "/surveys/questions",
            data={
                "label": "  Alts?  ",
                "placeholder": "",
                "long": "1",
                "required": "1",
            },
        )
    body = res.json()
    assert body["toast_type"] == "success"
    assert "Alts?" in body["html"]
    [question] = await _questions(empty)
    assert (question.label, question.placeholder, question.long, question.required) == (
        "Alts?",
        None,
        True,
        True,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("label", "placeholder"),
    [("", ""), ("   ", ""), ("x" * 46, ""), ("ok", "p" * 101)],
)
async def test_add_question_rejects_invalid_text(
    empty: AsyncSession, label: str, placeholder: str
) -> None:
    async with _client(empty) as client:
        res = await client.post(
            "/surveys/questions", data={"label": label, "placeholder": placeholder}
        )
    body = res.json()
    assert body["toast_type"] == "error"
    assert "html" not in body
    assert await _questions(empty) == []


@pytest.mark.asyncio
async def test_add_question_refuses_past_discord_modal_limit(
    empty: AsyncSession,
) -> None:
    for i in range(MAX_CUSTOM_QUESTIONS):
        await _add(empty, f"Q{i}", i + 1)
    async with _client(empty) as client:
        res = await client.post("/surveys/questions", data={"label": "one too many"})
    assert res.json()["toast_type"] == "error"
    assert len(await _questions(empty)) == MAX_CUSTOM_QUESTIONS


@pytest.mark.asyncio
async def test_edit_question_unchecked_boxes_clear_flags(empty: AsyncSession) -> None:
    question = SurveyQuestion(sort_order=1, label="Old", long=True, required=True)
    empty.add(question)
    await empty.commit()
    async with _client(empty) as client:
        res = await client.post(
            f"/surveys/questions/{question.id}",
            data={"label": "New", "placeholder": "hint"},
        )
    assert res.json()["toast_type"] == "success"
    [edited] = await _questions(empty)
    assert (edited.label, edited.placeholder, edited.long, edited.required) == (
        "New",
        "hint",
        False,
        False,
    )


@pytest.mark.asyncio
async def test_edit_unknown_question_is_404(empty: AsyncSession) -> None:
    async with _client(empty) as client:
        res = await client.post("/surveys/questions/999999", data={"label": "x"})
    assert res.status_code == 404


@pytest.mark.asyncio
async def test_move_question_swaps_and_renumbers_gapped_orders(
    empty: AsyncSession,
) -> None:
    first = await _add(empty, "A", 3)
    second = await _add(empty, "B", 7)
    async with _client(empty) as client:
        res = await client.post(
            f"/surveys/questions/{second.id}/move", data={"direction": "up"}
        )
    assert res.status_code == 200
    assert [(q.label, q.sort_order) for q in await _questions(empty)] == [
        ("B", 1),
        ("A", 2),
    ]

    async with _client(empty) as client:
        await client.post(
            f"/surveys/questions/{first.id}/move", data={"direction": "up"}
        )
    assert [q.label for q in await _questions(empty)] == ["A", "B"]


@pytest.mark.asyncio
async def test_move_past_the_end_is_a_no_op(empty: AsyncSession) -> None:
    only = await _add(empty, "A", 1)
    async with _client(empty) as client:
        res = await client.post(
            f"/surveys/questions/{only.id}/move", data={"direction": "down"}
        )
    assert res.status_code == 200
    assert [q.label for q in await _questions(empty)] == ["A"]


@pytest.mark.asyncio
async def test_move_rejects_bad_direction(empty: AsyncSession) -> None:
    only = await _add(empty, "A", 1)
    async with _client(empty) as client:
        res = await client.post(
            f"/surveys/questions/{only.id}/move", data={"direction": "sideways"}
        )
    assert res.status_code == 422


@pytest.mark.asyncio
async def test_delete_question_keeps_past_answers(empty: AsyncSession) -> None:
    question = await _add(empty, "Alts?", 1)
    survey = SeasonSurvey(
        discord_id="1",
        discord_username="u",
        discord_display_name="U",
        ingame_name="Someone",
        wow_class="Mage",
        role="Ranged DPS",
        answers=[{"question": "Alts?", "answer": "a priest"}],
        submitted_at=datetime(2026, 11, 1, tzinfo=timezone.utc),
    )
    empty.add(survey)
    await empty.commit()
    async with _client(empty) as client:
        res = await client.post(f"/surveys/questions/{question.id}/delete")
    assert res.json()["toast_type"] == "success"
    assert await _questions(empty) == []
    await empty.refresh(survey)
    assert survey.answers == [{"question": "Alts?", "answer": "a priest"}]


@pytest.mark.asyncio
async def test_update_embed_saves_text(empty: AsyncSession) -> None:
    async with _client(empty) as client:
        res = await client.post(
            "/surveys/embed", data={"title": " New title ", "description": "Body text"}
        )
    assert res.json()["toast_type"] == "success"
    empty.expire_all()
    app_settings = await get_app_settings(empty)
    assert app_settings.survey_embed_title == "New title"
    assert app_settings.survey_embed_description == "Body text"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("title", "description"),
    [("", "body"), ("title", "  "), ("t" * 257, "body"), ("title", "d" * 4097)],
)
async def test_update_embed_rejects_invalid_text(
    empty: AsyncSession, title: str, description: str
) -> None:
    before = (await get_app_settings(empty)).survey_embed_title
    async with _client(empty) as client:
        res = await client.post(
            "/surveys/embed", data={"title": title, "description": description}
        )
    assert res.json()["toast_type"] == "error"
    empty.expire_all()
    assert (await get_app_settings(empty)).survey_embed_title == before


@pytest.mark.asyncio
async def test_index_shows_answers_under_current_question_columns(
    empty: AsyncSession,
) -> None:
    await _add(empty, "Alts?", 1)
    season = await current_season(empty)
    empty.add(
        SeasonSurvey(
            discord_id="1",
            discord_username="u",
            discord_display_name="U",
            ingame_name="Someone",
            wow_class="Mage",
            role="Ranged DPS",
            answers=[
                {"question": "Alts?", "answer": "a priest"},
                {"question": "Removed question", "answer": "still shown when expanded"},
            ],
            submitted_at=datetime(2026, 11, 1, tzinfo=timezone.utc),
            season_id=season.id if season else None,
        )
    )
    await empty.commit()
    async with _client(empty) as client:
        res = await client.get("/surveys/")
    assert res.status_code == 200
    assert '<th class="px-4 py-3">Alts?</th>' in res.text
    assert "a priest" in res.text
    assert "still shown when expanded" in res.text
