"""Season survey limits and answer snapshotting, shared by bot/cogs/apply.py (which builds the
Discord modal from SurveyQuestion rows) and web/routers/surveys.py (which validates edits to them).

The limits are Discord's, not ours: a modal holds at most 5 text inputs, one of which is the
built-in "Who are you?" name field, and a text input's label caps at 45 characters and its
placeholder at 100. An embed title caps at 256 and its description at 4096.
"""

from collections.abc import Iterable

from shared.models import SurveyQuestion

MAX_CUSTOM_QUESTIONS = 4
MAX_LABEL_LENGTH = 45
MAX_PLACEHOLDER_LENGTH = 100
MAX_EMBED_TITLE_LENGTH = 256
MAX_EMBED_DESCRIPTION_LENGTH = 4096
SHORT_ANSWER_MAX_LENGTH = 500
LONG_ANSWER_MAX_LENGTH = 2000


def answer_max_length(question: SurveyQuestion) -> int:
    return LONG_ANSWER_MAX_LENGTH if question.long else SHORT_ANSWER_MAX_LENGTH


def snapshot_answers(
    questions: Iterable[SurveyQuestion], values: Iterable[str]
) -> list[dict[str, str]]:
    """Pair each question's label (as worded right now) with its submitted value, dropping blank
    answers. Storing the label rather than the question id means a later rename or delete of
    the question doesn't change or orphan what a past response says it was answering.
    """
    answers = []
    for question, value in zip(questions, values, strict=True):
        value = value.strip()
        if value:
            answers.append({"question": question.label, "answer": value})
    return answers
