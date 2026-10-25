from datetime import datetime, timezone
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.cogs.quiz import existing_text_answer, record_choice, record_text
from shared.models import Quiz, QuizAnswer, QuizQuestion
from shared.quiz import CHOICE, TEXT

NOW = datetime(2026, 10, 25, 20, 0, tzinfo=timezone.utc)
USER = SimpleNamespace(id=1234, display_name="Jaina")


async def _question(
    session: AsyncSession, kind: str = CHOICE, posted: bool = True
) -> QuizQuestion:
    quiz = Quiz(title="Test quiz", channel_id="1", created_at=NOW, started_at=NOW)
    session.add(quiz)
    await session.flush()
    question = QuizQuestion(
        quiz_id=quiz.id,
        sort_order=1,
        text="Who?",
        kind=kind,
        options=["A", "B", "C"] if kind == CHOICE else [],
        correct_index=1 if kind == CHOICE else None,
        points=1,
        message_id="99" if posted else None,
        posted_at=NOW if posted else None,
    )
    session.add(question)
    await session.flush()
    return question


async def _answers(session: AsyncSession, question_id: int) -> list[QuizAnswer]:
    return list(
        await session.scalars(
            select(QuizAnswer)
            .where(QuizAnswer.question_id == question_id)
            .execution_options(populate_existing=True)
        )
    )


async def test_records_choice_on_open_question(session: AsyncSession) -> None:
    question = await _question(session)
    reply = await record_choice(session, question.id, 2, USER)
    assert "**C**" in reply
    [answer] = await _answers(session, question.id)
    assert (answer.discord_id, answer.discord_display_name, answer.choice_index) == (
        "1234",
        "Jaina",
        2,
    )


async def test_reclick_overwrites_earlier_choice(session: AsyncSession) -> None:
    question = await _question(session)
    await record_choice(session, question.id, 0, USER)
    await record_choice(session, question.id, 1, USER)
    answers = await _answers(session, question.id)
    assert [a.choice_index for a in answers] == [1]


async def test_rejects_closed_question(session: AsyncSession) -> None:
    question = await _question(session)
    question.closed_at = NOW
    await session.flush()
    reply = await record_choice(session, question.id, 1, USER)
    assert "closed" in reply
    assert await _answers(session, question.id) == []


async def test_rejects_unposted_or_missing_question(session: AsyncSession) -> None:
    question = await _question(session, posted=False)
    assert "no longer exists" in await record_choice(session, question.id, 0, USER)
    assert "no longer exists" in await record_choice(session, 0, 0, USER)
    assert await _answers(session, question.id) == []


async def test_rejects_out_of_range_choice(session: AsyncSession) -> None:
    question = await _question(session)
    reply = await record_choice(session, question.id, 3, USER)
    assert "isn't one of" in reply
    assert await _answers(session, question.id) == []


async def test_records_and_edits_text_answer(session: AsyncSession) -> None:
    question = await _question(session, kind=TEXT)
    await record_text(session, question.id, "  first try ", USER)
    assert await existing_text_answer(session, question.id, USER) == "first try"
    await record_text(session, question.id, "second try", USER)
    answers = await _answers(session, question.id)
    assert [(a.text_answer, a.choice_index, a.score) for a in answers] == [
        ("second try", None, None)
    ]


async def test_rejects_blank_text_answer(session: AsyncSession) -> None:
    question = await _question(session, kind=TEXT)
    reply = await record_text(session, question.id, "   ", USER)
    assert "empty" in reply
    assert await _answers(session, question.id) == []


async def test_rejects_answer_of_the_wrong_kind(session: AsyncSession) -> None:
    text_question = await _question(session, kind=TEXT)
    choice_question = await _question(session)
    assert "no longer exists" in await record_choice(session, text_question.id, 0, USER)
    assert "no longer exists" in await record_text(
        session, choice_question.id, "hi", USER
    )
    assert await _answers(session, text_question.id) == []
    assert await _answers(session, choice_question.id) == []
