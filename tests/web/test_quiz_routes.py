"""Tests for /quiz/ (web/routers/quiz.py).

Real FastAPI app against the shared dev Postgres (rolled-back `session` fixture), auth deps
overridden, and the router's Discord REST calls replaced by a recorder so the whole host flow
(start, post, close, mark, finish) runs without touching Discord.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from shared.models import Quiz, QuizAnswer, QuizQuestion
from shared.quiz import CHOICE, TEXT
from web.deps import can_access_quiz, get_session, require_quiz_admin
from web.config import settings as quiz_router_settings
from web.main import app
from web.routers import quiz as quiz_router
from web.routers.quiz import parse_marks, parse_options, question_payload

NOW = datetime(2026, 10, 25, 20, 0, tzinfo=timezone.utc)
CHOICE_FORM = {"text": "Q", "options": ["a", "b", "", ""], "correct_index": "1"}


class FakeDiscord:
    """Records post/edit calls in place of web/discord_client.py's real REST calls."""

    def __init__(self) -> None:
        self.posts: list[dict[str, Any]] = []
        self.edits: list[tuple[str, dict[str, Any]]] = []
        self.fail = False

    async def post(self, client: Any, channel_id: str, payload: dict[str, Any]) -> str:
        if self.fail:
            raise httpx.ConnectError("boom")
        self.posts.append(payload)
        return str(1000 + len(self.posts))

    async def edit(
        self, client: Any, channel_id: str, message_id: str, payload: dict[str, Any]
    ) -> None:
        self.edits.append((message_id, payload))


@pytest.fixture
def discord(monkeypatch: pytest.MonkeyPatch) -> FakeDiscord:
    fake = FakeDiscord()
    monkeypatch.setattr(quiz_router, "post_message", fake.post)
    monkeypatch.setattr(quiz_router, "edit_message", fake.edit)
    return fake


@asynccontextmanager
async def _client(session: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    fake_user = {"email": "admin@example.com", "name": "Admin", "is_super_admin": True}
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[require_quiz_admin] = lambda: fake_user
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


def _choice_question(quiz_id: int, order: int, points: int = 1) -> QuizQuestion:
    return QuizQuestion(
        quiz_id=quiz_id,
        sort_order=order,
        text=f"Q{order}",
        kind=CHOICE,
        options=["x", "y"],
        correct_index=1,
        points=points,
    )


def _text_question(quiz_id: int, order: int) -> QuizQuestion:
    return QuizQuestion(
        quiz_id=quiz_id,
        sort_order=order,
        text=f"Q{order}",
        kind=TEXT,
        options=[],
        correct_index=None,
        points=5,
    )


async def _make_quiz(session: AsyncSession, kinds: list[str]) -> Quiz:
    quiz = Quiz(title="Season quiz", channel_id="555", created_at=NOW)
    session.add(quiz)
    await session.flush()
    for order, kind in enumerate(kinds, start=1):
        if kind == TEXT:
            session.add(_text_question(quiz.id, order))
        else:
            session.add(_choice_question(quiz.id, order, points=2))
    await session.flush()
    return quiz


async def _questions(session: AsyncSession, quiz_id: int) -> list[QuizQuestion]:
    quiz = await session.scalar(
        select(Quiz)
        .where(Quiz.id == quiz_id)
        .options(selectinload(Quiz.questions).selectinload(QuizQuestion.answers))
        .execution_options(populate_existing=True)
    )
    assert quiz is not None
    return quiz.questions


def _answer(question_id: int, discord_id: str, name: str, **fields: Any) -> QuizAnswer:
    return QuizAnswer(
        question_id=question_id,
        discord_id=discord_id,
        discord_display_name=name,
        answered_at=NOW,
        **fields,
    )


def _flash(resp: httpx.Response) -> str:
    assert resp.status_code == 303
    return httpx.URL(resp.headers["location"]).params.get("msg", "")


def test_parse_options_drops_trailing_blanks_and_strips() -> None:
    assert parse_options([" a ", "b", "", " "]) == ["a", "b"]


def test_parse_options_rejects_gap() -> None:
    assert isinstance(parse_options(["a", "b", "", "d"]), str)


def test_parse_options_rejects_too_few() -> None:
    assert isinstance(parse_options(["a", "", "", ""]), str)


def test_parse_marks_blank_is_unmarked_and_extra_fields_ignored() -> None:
    form = {"score_1": " 3 ", "score_2": "", "score_99": "5"}
    assert parse_marks(form, {1, 2, 3}) == {1: 3, 2: None, 3: None}


@pytest.mark.parametrize("raw", ["6", "-1", "2.5", "abc"])
def test_parse_marks_rejects_out_of_range_or_non_integer(raw: str) -> None:
    assert isinstance(parse_marks({"score_1": raw}, {1}), str)


def test_question_payload_open_choice_has_live_buttons() -> None:
    question = _choice_question(1, 1, points=2)
    question.id = 7
    question.options = ["x", "y", "z"]
    payload = question_payload(question, 2, 5)
    buttons = payload["components"][0]["components"]
    assert [b["custom_id"] for b in buttons] == ["quiz:7:0", "quiz:7:1", "quiz:7:2"]
    assert not any(b["disabled"] for b in buttons)
    assert payload["embeds"][0]["title"] == "Question 2/5 (2 points)"
    assert payload["allowed_mentions"] == {"parse": []}


def test_question_payload_closed_choice_reveals_answer() -> None:
    question = _choice_question(1, 1)
    question.id = 7
    question.closed_at = NOW
    question.answers = [QuizAnswer(choice_index=1), QuizAnswer(choice_index=0)]
    payload = question_payload(question, 1, 1)
    buttons = payload["components"][0]["components"]
    assert all(b["disabled"] for b in buttons)
    assert [b["style"] for b in buttons] == [2, 3]
    assert payload["embeds"][0]["footer"]["text"] == "2 answered, 1 correct"


def test_question_payload_text_has_single_answer_button_and_no_reveal() -> None:
    question = _text_question(1, 1)
    question.id = 8
    open_buttons = question_payload(question, 1, 1)["components"][0]["components"]
    assert [(b["custom_id"], b["disabled"]) for b in open_buttons] == [
        ("quiz:8:text", False)
    ]

    question.closed_at = NOW
    question.answers = [QuizAnswer(text_answer="secret")]
    closed = question_payload(question, 1, 1)
    assert closed["components"][0]["components"][0]["disabled"] is True
    assert "secret" not in str(closed)


async def test_add_choice_question_validates_correct_index_and_points(
    session: AsyncSession, discord: FakeDiscord
) -> None:
    quiz = await _make_quiz(session, [])
    async with _client(session) as client:
        url = f"/quiz/{quiz.id}/questions/choice"
        await client.post(url, data={**CHOICE_FORM, "correct_index": "2"})
        await client.post(url, data={**CHOICE_FORM, "points": "0"})
        await client.post(url, data={**CHOICE_FORM, "points": "3"})
    questions = await _questions(session, quiz.id)
    assert [(q.kind, q.options, q.correct_index, q.points) for q in questions] == [
        (CHOICE, ["a", "b"], 1, 3)
    ]


async def test_add_text_question(session: AsyncSession, discord: FakeDiscord) -> None:
    quiz = await _make_quiz(session, [])
    async with _client(session) as client:
        await client.post(f"/quiz/{quiz.id}/questions/text", data={"text": " Why? "})
    [question] = await _questions(session, quiz.id)
    assert (question.kind, question.text, question.options) == (TEXT, "Why?", [])


async def test_questions_locked_once_started(
    session: AsyncSession, discord: FakeDiscord
) -> None:
    quiz = await _make_quiz(session, [CHOICE])
    quiz.started_at = NOW
    await session.flush()
    async with _client(session) as client:
        await client.post(f"/quiz/{quiz.id}/questions/choice", data=CHOICE_FORM)
        await client.post(f"/quiz/{quiz.id}/questions/text", data={"text": "Q"})
    assert len(await _questions(session, quiz.id)) == 1


async def test_full_host_flow_with_marking(
    session: AsyncSession, discord: FakeDiscord
) -> None:
    quiz = await _make_quiz(session, [CHOICE, TEXT])
    async with _client(session) as client:
        await client.post(f"/quiz/{quiz.id}/start")
        await client.post(f"/quiz/{quiz.id}/next")
        await client.post(f"/quiz/{quiz.id}/next")

        choice_q, text_q = await _questions(session, quiz.id)
        assert choice_q.message_id == "1002"
        assert text_q.posted_at is None
        session.add(_answer(choice_q.id, "42", "Jaina", choice_index=1))
        await session.flush()
        live = (await client.get(f"/quiz/{quiz.id}/live")).json()
        assert ">1<" in live["#quiz-live"]
        assert "Jaina" in live[f"#question-{choice_q.id}"]
        assert "Open: 1 answered" in live[f"#question-{choice_q.id}"]

        await client.post(f"/quiz/{quiz.id}/close")
        await client.post(f"/quiz/{quiz.id}/next")
        session.add_all(
            [
                _answer(text_q.id, "42", "Jaina", text_answer="good"),
                _answer(text_q.id, "43", "Thrall", text_answer="great"),
            ]
        )
        await session.flush()
        await client.post(f"/quiz/{quiz.id}/close")

        assert "Mark every" in _flash(await client.post(f"/quiz/{quiz.id}/finish"))
        jaina, thrall = sorted(
            (await _questions(session, quiz.id))[1].answers, key=lambda a: a.discord_id
        )
        marks_url = f"/quiz/{quiz.id}/questions/{text_q.id}/marks"
        await client.post(marks_url, data={f"score_{jaina.id}": "9"})
        assert all(
            a.score is None for a in (await _questions(session, quiz.id))[1].answers
        )
        await client.post(
            marks_url, data={f"score_{jaina.id}": "2", f"score_{thrall.id}": "5"}
        )
        await client.post(f"/quiz/{quiz.id}/finish")

    assert len(discord.posts) == 4
    assert [message_id for message_id, _ in discord.edits] == ["1002", "1003"]
    assert discord.edits[0][1]["embeds"][0]["footer"]["text"] == "1 answered, 1 correct"
    standings = discord.posts[-1]["embeds"][0]["description"]
    assert standings.index("Thrall: 5/7") < standings.index("Jaina: 4/7")
    await session.refresh(quiz)
    assert quiz.finished_at is not None


async def test_marks_rejected_for_open_or_choice_question(
    session: AsyncSession, discord: FakeDiscord
) -> None:
    quiz = await _make_quiz(session, [CHOICE, TEXT])
    choice_q, text_q = await _questions(session, quiz.id)
    text_q.posted_at = NOW
    session.add(_answer(text_q.id, "42", "Jaina", text_answer="hi"))
    await session.flush()
    async with _client(session) as client:
        for question in (choice_q, text_q):
            resp = await client.post(
                f"/quiz/{quiz.id}/questions/{question.id}/marks", data={}
            )
            assert "Only closed free-text" in _flash(resp)


async def test_next_refused_while_question_open(
    session: AsyncSession, discord: FakeDiscord
) -> None:
    quiz = await _make_quiz(session, [CHOICE, CHOICE])
    async with _client(session) as client:
        await client.post(f"/quiz/{quiz.id}/start")
        await client.post(f"/quiz/{quiz.id}/next")
        assert "Close the current" in _flash(await client.post(f"/quiz/{quiz.id}/next"))
    assert (await _questions(session, quiz.id))[1].posted_at is None


async def test_failed_post_leaves_question_unposted(
    session: AsyncSession, discord: FakeDiscord
) -> None:
    quiz = await _make_quiz(session, [CHOICE])
    quiz.started_at = NOW
    await session.flush()
    discord.fail = True
    async with _client(session) as client:
        resp = await client.post(f"/quiz/{quiz.id}/next")
    assert "Couldn" in _flash(resp)
    assert (await _questions(session, quiz.id))[0].posted_at is None


async def test_detail_page_renders_draft_and_marking_states(
    session: AsyncSession, discord: FakeDiscord
) -> None:
    quiz = await _make_quiz(session, [CHOICE, TEXT])
    async with _client(session) as client:
        draft = await client.get(f"/quiz/{quiz.id}")
        assert draft.status_code == 200
        assert "Add a free-text question" in draft.text

        _, text_q = await _questions(session, quiz.id)
        quiz.started_at = NOW
        text_q.posted_at = NOW
        text_q.closed_at = NOW
        text_q.message_id = "1"
        session.add(_answer(text_q.id, "42", "Jaina", text_answer="my <b>answer</b>"))
        await session.flush()
        marking = await client.get(f"/quiz/{quiz.id}")
    assert marking.status_code == 200
    assert "my &lt;b&gt;answer&lt;/b&gt;" in marking.text
    assert "1 free-text answer to mark" in marking.text


async def test_live_poll_before_any_question_has_no_card(
    session: AsyncSession, discord: FakeDiscord
) -> None:
    quiz = await _make_quiz(session, [CHOICE])
    quiz.started_at = NOW
    await session.flush()
    async with _client(session) as client:
        live = (await client.get(f"/quiz/{quiz.id}/live")).json()
    assert list(live) == ["#quiz-live"]


async def test_detail_page_shows_who_picked_each_option(
    session: AsyncSession, discord: FakeDiscord
) -> None:
    quiz = await _make_quiz(session, [CHOICE])
    [question] = await _questions(session, quiz.id)
    quiz.started_at = NOW
    question.posted_at = NOW
    question.closed_at = NOW
    session.add_all(
        [
            _answer(question.id, "42", "Jaina", choice_index=0),
            _answer(question.id, "43", "Thrall", choice_index=1),
        ]
    )
    await session.flush()
    async with _client(session) as client:
        page = (await client.get(f"/quiz/{quiz.id}")).text
    option_x = page.index("</span> x")
    option_y = page.index("</span> y")
    assert option_x < page.index("Jaina") < option_y < page.index("Thrall")


def test_question_payload_wraps_buttons_five_per_row() -> None:
    question = _choice_question(1, 1)
    question.id = 7
    question.options = [f"o{i}" for i in range(10)]
    rows = question_payload(question, 1, 1)["components"]
    assert [[b["label"] for b in row["components"]] for row in rows] == [
        ["A", "B", "C", "D", "E"],
        ["F", "G", "H", "I", "J"],
    ]


async def test_add_choice_question_accepts_ten_options_but_not_eleven(
    session: AsyncSession, discord: FakeDiscord
) -> None:
    quiz = await _make_quiz(session, [])
    async with _client(session) as client:
        url = f"/quiz/{quiz.id}/questions/choice"
        eleven = [f"o{i}" for i in range(11)]
        assert "at most" in _flash(
            await client.post(url, data={**CHOICE_FORM, "options": eleven})
        )
        await client.post(url, data={**CHOICE_FORM, "options": eleven[:10]})
    [question] = await _questions(session, quiz.id)
    assert len(question.options) == 10


def test_can_access_quiz(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        quiz_router_settings,
        "quiz_admin_emails",
        " Quizmaster@Example.com ,other@x.com",
    )
    assert can_access_quiz({"email": "quizmaster@example.com", "is_super_admin": False})
    assert can_access_quiz({"email": "boss@example.com", "is_super_admin": True})
    assert not can_access_quiz(
        {"email": "officer@example.com", "is_super_admin": False}
    )
    assert not can_access_quiz({"is_super_admin": False})


async def test_quiz_pages_forbidden_to_other_officers(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        quiz_router_settings, "quiz_admin_emails", "quizmaster@example.com"
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        app.dependency_overrides[get_session] = lambda: session
        try:
            # No real session cookie: patch the session lookup the dependency reads from.
            monkeypatch.setattr(
                "web.deps.get_real_user",
                lambda request: {
                    "email": "officer@example.com",
                    "is_super_admin": False,
                },
            )
            officer = await client.get("/quiz/")
            monkeypatch.setattr(
                "web.deps.get_real_user",
                lambda request: {
                    "email": "quizmaster@example.com",
                    "is_super_admin": False,
                },
            )
            quizmaster = await client.post(
                "/quiz/", data={"title": "", "channel_id": "1"}
            )
        finally:
            app.dependency_overrides.clear()
    assert officer.status_code == 403
    assert quizmaster.status_code == 303


async def test_reorder_rewrites_sort_order(
    session: AsyncSession, discord: FakeDiscord
) -> None:
    quiz = await _make_quiz(session, [CHOICE, TEXT, CHOICE])
    first, second, third = await _questions(session, quiz.id)
    async with _client(session) as client:
        resp = await client.post(
            f"/quiz/{quiz.id}/questions/reorder",
            json={"question_ids": [third.id, first.id, second.id]},
        )
    assert resp.status_code == 200
    assert [q.id for q in await _questions(session, quiz.id)] == [
        third.id,
        first.id,
        second.id,
    ]


@pytest.mark.parametrize(
    "ids", [lambda q: [q[0].id], lambda q: [q[0].id, q[0].id], lambda q: ["x", q[1].id]]
)
async def test_reorder_rejects_ids_not_matching_the_quiz(
    session: AsyncSession, discord: FakeDiscord, ids: Any
) -> None:
    quiz = await _make_quiz(session, [CHOICE, CHOICE])
    questions = await _questions(session, quiz.id)
    async with _client(session) as client:
        resp = await client.post(
            f"/quiz/{quiz.id}/questions/reorder", json={"question_ids": ids(questions)}
        )
    assert resp.status_code == 400


async def test_reorder_refused_once_started(
    session: AsyncSession, discord: FakeDiscord
) -> None:
    quiz = await _make_quiz(session, [CHOICE, CHOICE])
    first, second = await _questions(session, quiz.id)
    quiz.started_at = NOW
    await session.flush()
    async with _client(session) as client:
        resp = await client.post(
            f"/quiz/{quiz.id}/questions/reorder",
            json={"question_ids": [second.id, first.id]},
        )
    assert resp.status_code == 409
    assert [q.id for q in await _questions(session, quiz.id)] == [first.id, second.id]
