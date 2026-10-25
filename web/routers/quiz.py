"""/quiz/ -- the super admin plus the `QUIZ_ADMIN_EMAILS` allowlist (web/deps.py:can_access_quiz),
not every officer. Build a quiz, then host it live in Discord.

Building
--------
A quiz is a title plus the Discord text channel it runs in (picked from
`web/discord_client.py:fetch_text_channels`), then questions added one at a time, each either
multiple choice (2-10 options, worth an officer-set number of points) or free text (marked 0-5
per answer by an officer afterwards). Questions can only be added/deleted while the quiz is still
a draft, so nothing changes under a question that's already been asked; likewise drafts are
reordered by dragging (`POST /quiz/{id}/questions/reorder`), never a started quiz.

Hosting
-------
Every step is one officer click, never a timer, so the host controls the pace over voice:

1. Start: posts an intro message and stamps `Quiz.started_at`.
2. Post next question: posts the question with one button per option, or a single Answer
   button that opens a modal for free text (custom_ids handled by bot/cogs/quiz.py).
3. Close: stamps `closed_at` (answers stop being accepted from that commit on), then edits the
   Discord message to disable the buttons. Multiple choice is revealed there and then (correct
   button highlighted, answered/correct counts); free text only shows the answered count, and
   its answers appear on this page to mark. Free-text answers are deliberately not posted to
   Discord (yet).
4. Repeat 2-3, then Finish: posts the leaderboard and stamps `Quiz.finished_at`. Refused while
   any free-text answer is still unmarked, so nobody silently scores 0 for one.

The web process posts and edits these messages itself over REST rather than handing off to the
bot through a polled DB flag (the BoE notification pattern), since a minute's lag per step would
stall a live quiz. Discord is called before the DB commit when posting, so a failed post leaves
the quiz exactly where it was; closing commits first so answers stop even if the message edit
then fails (reported as an error toast).

Every question card shows who answered what (names under each multiple-choice option, free-text
answers listed). The open question's card and answer count are polled from `GET
/quiz/{id}/live` every few seconds, read-only, so the host can watch answers come in.

Scoring counts only closed questions (shared/quiz.py:build_leaderboard). Marks can still be
changed after Finish, which updates this page's standings but not the already-posted message.
"""

from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from shared.models import Quiz, QuizQuestion, Raider
from shared.quiz import (
    CHOICE,
    MAX_CHOICE_POINTS,
    MAX_OPTIONS,
    MAX_TEXT_SCORE,
    MIN_OPTIONS,
    TEXT,
    LeaderboardRow,
    build_leaderboard,
    max_points,
    option_letter,
    unmarked_count,
)
from web.discord_client import edit_message, fetch_text_channels, post_message
from web.deps import get_session, require_quiz_admin

router = APIRouter(prefix="/quiz", dependencies=[Depends(require_quiz_admin)])
templates = Jinja2Templates(directory="web/templates")
templates.env.globals["option_letter"] = option_letter
templates.env.globals["MAX_TEXT_SCORE"] = MAX_TEXT_SCORE
templates.env.globals["MAX_CHOICE_POINTS"] = MAX_CHOICE_POINTS
templates.env.globals["MAX_OPTIONS"] = MAX_OPTIONS

EMBED_COLOR = 0xFACC15
BUTTON_PRIMARY = 1
BUTTON_SECONDARY = 2
BUTTON_SUCCESS = 3
# Discord's limit per action row; a question with more options wraps onto further rows.
BUTTONS_PER_ROW = 5
MEDALS = ["\N{FIRST PLACE MEDAL}", "\N{SECOND PLACE MEDAL}", "\N{THIRD PLACE MEDAL}"]
# Question/option text is officer-typed; never let a stray "@everyone" in it ping anyone.
NO_MENTIONS: dict[str, Any] = {"parse": []}


def _redirect(
    url: str, msg: str | None = None, msg_type: str = "error"
) -> RedirectResponse:
    if msg:
        url = f"{url}?msg={quote(msg)}&type={msg_type}"
    return RedirectResponse(url=url, status_code=303)


def _discord_error(exc: httpx.HTTPError) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"Discord returned {exc.response.status_code}: {exc.response.text[:200]}"
    return f"Couldn't reach Discord: {exc}"


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'s' if count != 1 else ''}"


def parse_options(raw: list[str]) -> list[str] | str:
    """Return the non-blank options in order, or an error message.

    Trailing blanks are dropped (unused option rows left empty), but a blank between
    filled options is rejected rather than silently closed up, since that would shift the
    letters the officer picked the correct answer by.
    """
    options = [o.strip() for o in raw]
    while options and not options[-1]:
        options.pop()
    if len(options) < MIN_OPTIONS:
        return f"A question needs at least {MIN_OPTIONS} options."
    if len(options) > MAX_OPTIONS:
        return f"A question can have at most {MAX_OPTIONS} options."
    if not all(options):
        return "Fill the options in order, with no gaps (e.g. A, B, C, not A, B, D)."
    return options


def parse_marks(
    form: dict[str, str], answer_ids: set[int]
) -> dict[int, int | None] | str:
    """Map each `score_<answer id>` form field to a 0-MAX_TEXT_SCORE mark (blank -> unmarked),
    or return an error message. Fields for answers not on this question are ignored.
    """
    marks: dict[int, int | None] = {}
    for answer_id in answer_ids:
        raw = form.get(f"score_{answer_id}", "").strip()
        if not raw:
            marks[answer_id] = None
            continue
        if not raw.isdigit() or int(raw) > MAX_TEXT_SCORE:
            return f"Marks must be whole numbers from 0 to {MAX_TEXT_SCORE}."
        marks[answer_id] = int(raw)
    return marks


def _button(style: int, label: str, custom_id: str, disabled: bool) -> dict[str, Any]:
    return {
        "type": 2,
        "style": style,
        "label": label,
        "custom_id": custom_id,
        "disabled": disabled,
    }


def _choice_parts(
    question: QuizQuestion, closed: bool
) -> tuple[str, str, list[dict[str, Any]]]:
    """(description, footer, buttons) for a multiple-choice question."""
    lines = []
    buttons = []
    for i, option in enumerate(question.options):
        is_correct = i == question.correct_index
        tick = " \N{WHITE HEAVY CHECK MARK}" if closed and is_correct else ""
        lines.append(f"**{option_letter(i)}.** {option}{tick}")
        if not closed:
            style = BUTTON_PRIMARY
        else:
            style = BUTTON_SUCCESS if is_correct else BUTTON_SECONDARY
        buttons.append(
            _button(style, option_letter(i), f"quiz:{question.id}:{i}", closed)
        )
    if closed:
        correct = sum(
            a.choice_index == question.correct_index for a in question.answers
        )
        footer = f"{len(question.answers)} answered, {correct} correct"
    else:
        footer = "Your answer is only visible to you. You can change it."
    description = f"{question.text}\n\n" + "\n".join(lines)
    return description, footer, buttons


def _text_parts(
    question: QuizQuestion, closed: bool
) -> tuple[str, str, list[dict[str, Any]]]:
    """(description, footer, buttons) for a free-text question."""
    if closed:
        footer = f"{len(question.answers)} answered. Officers are marking the answers."
    else:
        footer = (
            "Click Answer to type yours. Only officers see it. "
            "You can change it until the question closes."
        )
    button = _button(
        BUTTON_SECONDARY if closed else BUTTON_PRIMARY,
        "Answer",
        f"quiz:{question.id}:text",
        closed,
    )
    return question.text, footer, [button]


def question_payload(question: QuizQuestion, number: int, total: int) -> dict[str, Any]:
    """The Discord message for one question: open (buttons live) until `closed_at` is set,
    then the closed version (buttons disabled; multiple choice also reveals the answer).
    """
    closed = question.closed_at is not None
    if question.kind == TEXT:
        description, footer, buttons = _text_parts(question, closed)
        worth = f"free text, marked out of {MAX_TEXT_SCORE}"
    else:
        description, footer, buttons = _choice_parts(question, closed)
        worth = _plural(question.points, "point")
    return {
        "embeds": [
            {
                "title": f"Question {number}/{total} ({worth})",
                "description": description,
                "footer": {"text": footer},
                "color": EMBED_COLOR,
            }
        ],
        "components": [
            {"type": 1, "components": buttons[i : i + BUTTONS_PER_ROW]}
            for i in range(0, len(buttons), BUTTONS_PER_ROW)
        ],
        "allowed_mentions": NO_MENTIONS,
    }


def leaderboard_payload(
    title: str, rows: list[LeaderboardRow], possible: int
) -> dict[str, Any]:
    lines = []
    for row in rows:
        prefix = MEDALS[row.rank - 1] if row.rank <= len(MEDALS) else f"{row.rank}."
        lines.append(f"{prefix} {row.name}: {row.points}/{possible}")
    return {
        "embeds": [
            {
                "title": f"{title}: final standings",
                "description": "\n".join(lines) or "Nobody answered.",
                "color": EMBED_COLOR,
            }
        ],
        "allowed_mentions": NO_MENTIONS,
    }


async def _load_quiz(session: AsyncSession, quiz_id: int) -> Quiz:
    quiz = await session.scalar(
        select(Quiz)
        .where(Quiz.id == quiz_id)
        .options(selectinload(Quiz.questions).selectinload(QuizQuestion.answers))
        .execution_options(populate_existing=True)
    )
    if quiz is None:
        raise HTTPException(status_code=404)
    return quiz


def _live_question(quiz: Quiz) -> QuizQuestion | None:
    """The last posted question, open or closed, or None before the first is posted."""
    posted = [q for q in quiz.questions if q.posted_at is not None]
    return posted[-1] if posted else None


def _next_question(quiz: Quiz) -> QuizQuestion | None:
    return next((q for q in quiz.questions if q.posted_at is None), None)


async def _raider_names(session: AsyncSession) -> dict[str, str]:
    rows = await session.execute(
        select(Raider.discord_id, Raider.character_name).where(
            Raider.discord_id.is_not(None)
        )
    )
    return {discord_id: name for discord_id, name in rows.all()}


@router.get("/", response_class=HTMLResponse)
async def quiz_index(
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_quiz_admin),
) -> HTMLResponse:
    quizzes = list(await session.scalars(select(Quiz).order_by(Quiz.created_at.desc())))
    channels: list[dict[str, Any]] = []
    channel_error = None
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            channels = await fetch_text_channels(client)
    except httpx.HTTPError as exc:
        channel_error = _discord_error(exc)
    channel_names = {c["id"]: c["name"] for c in channels}
    return templates.TemplateResponse(
        request,
        "quiz/index.html",
        {
            "user": user,
            "quizzes": quizzes,
            "channels": channels,
            "channel_names": channel_names,
            "channel_error": channel_error,
        },
    )


@router.post("/")
async def create_quiz(
    title: str = Form(...),
    channel_id: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    title = title.strip()
    if not title or not channel_id.isdigit():
        return _redirect("/quiz/", "Give the quiz a title and pick a channel.")
    quiz = Quiz(
        title=title[:100], channel_id=channel_id, created_at=datetime.now(timezone.utc)
    )
    session.add(quiz)
    await session.commit()
    return _redirect(f"/quiz/{quiz.id}")


@router.get("/{quiz_id}", response_class=HTMLResponse)
async def quiz_detail(
    quiz_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_quiz_admin),
) -> HTMLResponse:
    quiz = await _load_quiz(session, quiz_id)
    raider_names = await _raider_names(session)
    return templates.TemplateResponse(
        request,
        "quiz/detail.html",
        {
            "user": user,
            "quiz": quiz,
            "live": _live_question(quiz),
            "next_question": _next_question(quiz),
            "raider_names": raider_names,
            "leaderboard": build_leaderboard(quiz.questions, raider_names),
            "unmarked": unmarked_count(quiz.questions),
        },
    )


@router.get("/{quiz_id}/live")
async def quiz_live(
    quiz_id: int, session: AsyncSession = Depends(get_session)
) -> JSONResponse:
    """{selector: html} for the answer count and, while one is open, the open question's card
    (who has answered what so far)."""
    quiz = await _load_quiz(session, quiz_id)
    live = _live_question(quiz)
    fragments = templates.get_template("quiz/_fragments.html").module
    body = {"#quiz-live": str(fragments.render_live(quiz, live))}
    if live is not None:
        number = quiz.questions.index(live) + 1
        body[f"#question-{live.id}"] = str(
            fragments.render_question(quiz, live, number, await _raider_names(session))
        )
    return JSONResponse(body)


async def _add_question(
    session: AsyncSession, quiz_id: int, text: str, **fields: Any
) -> RedirectResponse:
    """Append a question to a draft quiz, once the caller has validated its per-kind fields."""
    quiz = await _load_quiz(session, quiz_id)
    url = f"/quiz/{quiz_id}"
    if quiz.started_at is not None:
        return _redirect(url, "Questions can't be added once the quiz has started.")
    text = text.strip()
    if not text:
        return _redirect(url, "The question needs some text.")
    next_order = max((q.sort_order for q in quiz.questions), default=0) + 1
    session.add(
        QuizQuestion(quiz_id=quiz.id, sort_order=next_order, text=text[:500], **fields)
    )
    await session.commit()
    return _redirect(url, "Question added.", "success")


@router.post("/{quiz_id}/questions/choice")
async def add_choice_question(
    quiz_id: int,
    text: str = Form(...),
    options: list[str] = Form([]),
    correct_index: int = Form(...),
    points: int = Form(1),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    url = f"/quiz/{quiz_id}"
    parsed = parse_options(options)
    if isinstance(parsed, str):
        return _redirect(url, parsed)
    if not 0 <= correct_index < len(parsed):
        return _redirect(url, "Pick which of the filled-in options is correct.")
    if not 1 <= points <= MAX_CHOICE_POINTS:
        return _redirect(url, f"Points must be between 1 and {MAX_CHOICE_POINTS}.")
    return await _add_question(
        session,
        quiz_id,
        text,
        kind=CHOICE,
        options=parsed,
        correct_index=correct_index,
        points=points,
    )


@router.post("/{quiz_id}/questions/text")
async def add_text_question(
    quiz_id: int,
    text: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    return await _add_question(
        session,
        quiz_id,
        text,
        kind=TEXT,
        options=[],
        correct_index=None,
        points=MAX_TEXT_SCORE,
    )


@router.post("/{quiz_id}/questions/reorder")
async def reorder_questions(
    quiz_id: int, request: Request, session: AsyncSession = Depends(get_session)
) -> JSONResponse:
    """Persist a draft quiz's drag-to-reorder. Body: {"question_ids": [...]} in the new order,
    which must be exactly this quiz's questions; `sort_order` is rewritten to match. Refused
    once started, since posted questions' numbers in Discord would no longer line up.
    """
    quiz = await _load_quiz(session, quiz_id)
    if quiz.started_at is not None:
        raise HTTPException(status_code=409, detail="the quiz has already started")
    data = await request.json()
    ids = data.get("question_ids") if isinstance(data, dict) else None
    by_id = {q.id: q for q in quiz.questions}
    valid = isinstance(ids, list) and all(type(i) is int for i in ids)
    if not valid or sorted(ids) != sorted(by_id):
        raise HTTPException(
            status_code=400, detail="question list doesn't match this quiz"
        )
    for order, question_id in enumerate(ids, start=1):
        by_id[question_id].sort_order = order
    await session.commit()
    return JSONResponse({"ok": True})


@router.post("/{quiz_id}/questions/{question_id}/delete")
async def delete_question(
    quiz_id: int, question_id: int, session: AsyncSession = Depends(get_session)
) -> RedirectResponse:
    quiz = await _load_quiz(session, quiz_id)
    url = f"/quiz/{quiz_id}"
    if quiz.started_at is not None:
        return _redirect(url, "Questions can't be deleted once the quiz has started.")
    question = next((q for q in quiz.questions if q.id == question_id), None)
    if question is not None:
        await session.delete(question)
        await session.commit()
    return _redirect(url)


@router.post("/{quiz_id}/questions/{question_id}/marks")
async def save_marks(
    quiz_id: int,
    question_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    quiz = await _load_quiz(session, quiz_id)
    url = f"/quiz/{quiz_id}"
    question = next((q for q in quiz.questions if q.id == question_id), None)
    if question is None or question.kind != TEXT or question.closed_at is None:
        return _redirect(url, "Only closed free-text questions can be marked.")
    form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
    marks = parse_marks(form, {a.id for a in question.answers})
    if isinstance(marks, str):
        return _redirect(url, marks)
    for answer in question.answers:
        answer.score = marks[answer.id]
    await session.commit()
    return _redirect(url, "Marks saved.", "success")


@router.post("/{quiz_id}/delete")
async def delete_quiz(
    quiz_id: int, session: AsyncSession = Depends(get_session)
) -> RedirectResponse:
    quiz = await _load_quiz(session, quiz_id)
    await session.delete(quiz)
    await session.commit()
    return _redirect("/quiz/", "Quiz deleted.", "success")


@router.post("/{quiz_id}/start")
async def start_quiz(
    quiz_id: int, session: AsyncSession = Depends(get_session)
) -> RedirectResponse:
    quiz = await _load_quiz(session, quiz_id)
    url = f"/quiz/{quiz_id}"
    if quiz.started_at is not None:
        return _redirect(url, "This quiz has already started.")
    if not quiz.questions:
        return _redirect(url, "Add at least one question first.")
    payload = {
        "embeds": [
            {
                "title": f"{quiz.title} is starting!",
                "description": (
                    f"{_plural(len(quiz.questions), 'question')}. For multiple choice, "
                    "click a letter. For free text, click Answer and type it in; "
                    f"officers mark those out of {MAX_TEXT_SCORE}. Nobody else sees "
                    "your answer, and you can change it until the question closes."
                ),
                "color": EMBED_COLOR,
            }
        ],
        "allowed_mentions": NO_MENTIONS,
    }
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            await post_message(client, quiz.channel_id, payload)
    except httpx.HTTPError as exc:
        return _redirect(url, _discord_error(exc))
    quiz.started_at = datetime.now(timezone.utc)
    await session.commit()
    return _redirect(url)


@router.post("/{quiz_id}/next")
async def post_next_question(
    quiz_id: int, session: AsyncSession = Depends(get_session)
) -> RedirectResponse:
    quiz = await _load_quiz(session, quiz_id)
    url = f"/quiz/{quiz_id}"
    if quiz.started_at is None or quiz.finished_at is not None:
        return _redirect(url, "The quiz isn't running.")
    live = _live_question(quiz)
    if live is not None and live.closed_at is None:
        return _redirect(url, "Close the current question first.")
    question = _next_question(quiz)
    if question is None:
        return _redirect(
            url, "No questions left. Finish the quiz to post the standings."
        )
    number = quiz.questions.index(question) + 1
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            question.message_id = await post_message(
                client,
                quiz.channel_id,
                question_payload(question, number, len(quiz.questions)),
            )
    except httpx.HTTPError as exc:
        return _redirect(url, _discord_error(exc))
    question.posted_at = datetime.now(timezone.utc)
    await session.commit()
    return _redirect(url)


@router.post("/{quiz_id}/close")
async def close_question(
    quiz_id: int, session: AsyncSession = Depends(get_session)
) -> RedirectResponse:
    quiz = await _load_quiz(session, quiz_id)
    url = f"/quiz/{quiz_id}"
    live = _live_question(quiz)
    if live is None or live.closed_at is not None:
        return _redirect(url, "There's no open question to close.")
    live.closed_at = datetime.now(timezone.utc)
    await session.commit()

    # Re-read so answers that committed while the close was waiting on the bot's FOR SHARE
    # lock (see bot/cogs/quiz.py:_open_question) are in the closed message's counts.
    quiz = await _load_quiz(session, quiz_id)
    live = _live_question(quiz)
    if live is None or live.message_id is None:
        return _redirect(url, "Question closed, but its Discord message id is missing.")
    number = quiz.questions.index(live) + 1
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            await edit_message(
                client,
                quiz.channel_id,
                live.message_id,
                question_payload(live, number, len(quiz.questions)),
            )
    except httpx.HTTPError as exc:
        return _redirect(
            url,
            f"Question closed, but updating it in Discord failed. {_discord_error(exc)}",
        )
    return _redirect(url)


@router.post("/{quiz_id}/finish")
async def finish_quiz(
    quiz_id: int, session: AsyncSession = Depends(get_session)
) -> RedirectResponse:
    quiz = await _load_quiz(session, quiz_id)
    url = f"/quiz/{quiz_id}"
    if quiz.started_at is None or quiz.finished_at is not None:
        return _redirect(url, "The quiz isn't running.")
    live = _live_question(quiz)
    if live is not None and live.closed_at is None:
        return _redirect(url, "Close the current question first.")
    unmarked = unmarked_count(quiz.questions)
    if unmarked:
        return _redirect(url, f"Mark every free-text answer first ({unmarked} left).")
    possible = sum(max_points(q) for q in quiz.questions if q.posted_at is not None)
    rows = build_leaderboard(quiz.questions, await _raider_names(session))
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            await post_message(
                client,
                quiz.channel_id,
                leaderboard_payload(quiz.title, rows, possible),
            )
    except httpx.HTTPError as exc:
        return _redirect(url, _discord_error(exc))
    quiz.finished_at = datetime.now(timezone.utc)
    await session.commit()
    return _redirect(url, "Standings posted.", "success")
