"""Quiz helpers shared by the bot's answer buttons (bot/cogs/quiz.py) and /quiz/
(web/routers/quiz.py)."""

from dataclasses import dataclass

from shared.models import QuizAnswer, QuizQuestion

CHOICE = "choice"
TEXT = "text"
MIN_OPTIONS = 2
MAX_OPTIONS = 10
MAX_CHOICE_POINTS = 10
MAX_TEXT_SCORE = 5


def option_letter(index: int) -> str:
    """0 -> "A", 1 -> "B", ...: the label an option is shown and answered under."""
    return chr(ord("A") + index)


def answer_points(question: QuizQuestion, answer: QuizAnswer) -> int:
    """A correct choice answer scores the question's `points`; a text answer scores its
    officer-given mark, 0 while still unmarked."""
    if question.kind == TEXT:
        return answer.score or 0
    return question.points if answer.choice_index == question.correct_index else 0


def max_points(question: QuizQuestion) -> int:
    return MAX_TEXT_SCORE if question.kind == TEXT else question.points


def unmarked_count(questions: list[QuizQuestion]) -> int:
    """Answers to closed text questions an officer hasn't scored yet."""
    return sum(
        answer.score is None
        for question in questions
        if question.kind == TEXT and question.closed_at is not None
        for answer in question.answers
    )


@dataclass(frozen=True)
class LeaderboardRow:
    rank: int
    discord_id: str
    name: str
    points: int
    answered: int


def build_leaderboard(
    questions: list[QuizQuestion], raider_names: dict[str, str]
) -> list[LeaderboardRow]:
    """Total points per player (see answer_points), counting only closed questions so a live
    question's answers don't move the standings before it's revealed.

    `raider_names` maps a linked Discord id to its raider's character name; anyone else shows
    under the display name captured on the last question they answered. Tied totals share a
    rank (1, 1, 3), ordered by name within the tie.
    """
    points: dict[str, int] = {}
    answered: dict[str, int] = {}
    names: dict[str, str] = {}
    for question in questions:
        if question.closed_at is None:
            continue
        for answer in question.answers:
            uid = answer.discord_id
            answered[uid] = answered.get(uid, 0) + 1
            points[uid] = points.get(uid, 0) + answer_points(question, answer)
            names[uid] = raider_names.get(uid, answer.discord_display_name)

    ordered = sorted(answered, key=lambda uid: (-points[uid], names[uid].lower()))
    rows: list[LeaderboardRow] = []
    for position, uid in enumerate(ordered, start=1):
        tied_with_previous = rows and rows[-1].points == points[uid]
        rank = rows[-1].rank if tied_with_previous else position
        rows.append(LeaderboardRow(rank, uid, names[uid], points[uid], answered[uid]))
    return rows
