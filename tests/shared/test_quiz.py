from datetime import datetime, timezone

from shared.models import QuizAnswer, QuizQuestion
from shared.quiz import (
    CHOICE,
    TEXT,
    LeaderboardRow,
    build_leaderboard,
    max_points,
    option_letter,
    unmarked_count,
)

NOW = datetime(2026, 10, 25, 20, 0, tzinfo=timezone.utc)


def _choice(
    correct: int, answers: dict[str, int], closed: bool = True, points: int = 1
) -> QuizQuestion:
    return QuizQuestion(
        kind=CHOICE,
        options=["a", "b", "c"],
        correct_index=correct,
        points=points,
        closed_at=NOW if closed else None,
        answers=[
            QuizAnswer(
                discord_id=uid, discord_display_name=f"user{uid}", choice_index=c
            )
            for uid, c in answers.items()
        ],
    )


def _text(scores: dict[str, int | None], closed: bool = True) -> QuizQuestion:
    return QuizQuestion(
        kind=TEXT,
        options=[],
        points=5,
        closed_at=NOW if closed else None,
        answers=[
            QuizAnswer(
                discord_id=uid,
                discord_display_name=f"user{uid}",
                text_answer="answer",
                score=score,
            )
            for uid, score in scores.items()
        ],
    )


def test_option_letter() -> None:
    assert [option_letter(i) for i in range(4)] == ["A", "B", "C", "D"]


def test_leaderboard_empty_without_answers() -> None:
    assert build_leaderboard([], {}) == []
    assert build_leaderboard([_choice(0, {})], {}) == []


def test_leaderboard_scores_choice_points_per_question() -> None:
    questions = [
        _choice(0, {"1": 0, "2": 1}, points=3),
        _choice(2, {"1": 2, "2": 2}),
    ]
    assert build_leaderboard(questions, {}) == [
        LeaderboardRow(rank=1, discord_id="1", name="user1", points=4, answered=2),
        LeaderboardRow(rank=2, discord_id="2", name="user2", points=1, answered=2),
    ]


def test_leaderboard_adds_text_marks_and_unmarked_scores_zero() -> None:
    questions = [_choice(0, {"1": 0, "2": 0}), _text({"1": 4, "2": None})]
    rows = build_leaderboard(questions, {})
    assert [(r.name, r.points, r.answered) for r in rows] == [
        ("user1", 5, 2),
        ("user2", 1, 2),
    ]


def test_leaderboard_ignores_open_questions() -> None:
    questions = [
        _choice(0, {"1": 1}),
        _choice(0, {"1": 0}, closed=False),
        _text({"1": 5}, closed=False),
    ]
    rows = build_leaderboard(questions, {})
    assert [(r.points, r.answered) for r in rows] == [(0, 1)]


def test_leaderboard_ties_share_rank_and_skip_next() -> None:
    questions = [_choice(0, {"1": 0, "2": 0, "3": 1})]
    rows = build_leaderboard(questions, {})
    assert [(r.name, r.rank) for r in rows] == [
        ("user1", 1),
        ("user2", 1),
        ("user3", 3),
    ]


def test_leaderboard_prefers_linked_raider_name() -> None:
    rows = build_leaderboard([_choice(0, {"1": 0, "2": 0})], {"2": "Thrall"})
    assert [r.name for r in rows] == ["Thrall", "user1"]


def test_max_points() -> None:
    assert max_points(_choice(0, {}, points=3)) == 3
    assert max_points(_text({})) == 5


def test_unmarked_count_only_counts_closed_text_answers() -> None:
    questions = [
        _text({"1": None, "2": 3}),
        _text({"1": None}, closed=False),
        _choice(0, {"1": 0}),
    ]
    assert unmarked_count(questions) == 1
