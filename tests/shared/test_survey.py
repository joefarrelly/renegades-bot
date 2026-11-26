"""Tests for shared/survey.py's answer snapshotting."""

import pytest

from shared.models import SurveyQuestion
from shared.survey import (
    LONG_ANSWER_MAX_LENGTH,
    SHORT_ANSWER_MAX_LENGTH,
    answer_max_length,
    snapshot_answers,
)


def _question(label: str, long: bool = False) -> SurveyQuestion:
    return SurveyQuestion(sort_order=1, label=label, long=long, required=False)


def test_snapshot_pairs_labels_and_drops_blank_answers() -> None:
    questions = [_question("Alts?"), _question("Feedback"), _question("Anything else?")]
    assert snapshot_answers(questions, ["  a priest ", "   ", "no"]) == [
        {"question": "Alts?", "answer": "a priest"},
        {"question": "Anything else?", "answer": "no"},
    ]


def test_snapshot_with_no_questions_is_empty() -> None:
    assert snapshot_answers([], []) == []


def test_snapshot_rejects_mismatched_lengths() -> None:
    with pytest.raises(ValueError):
        snapshot_answers([_question("Alts?")], [])


def test_answer_max_length_follows_style() -> None:
    assert answer_max_length(_question("a")) == SHORT_ANSWER_MAX_LENGTH
    assert answer_max_length(_question("a", long=True)) == LONG_ANSWER_MAX_LENGTH
