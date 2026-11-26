"""add survey_questions, survey embed text, and season_surveys.answers

Replaces season_surveys.alts/feedback with an `answers` JSON list, seeding survey_questions with
those two original questions so the survey reads the same as before until an officer edits it.

Revision ID: 0140
Revises: 0139
Create Date: 2026-11-26
"""

import sqlalchemy as sa
from alembic import op

revision = "0140"
down_revision = "0139"
branch_labels = None
depends_on = None

_EMBED_TITLE = "End of Season Survey"
_EMBED_DESCRIPTION = (
    "With the tier wrapping up, we want to know what everyone is planning "
    "for next season, as well as get any feedback on how things have gone this time.\n\n"
    "Click the button below to fill it in. Takes about a minute."
)
_ALTS_LABEL = "Alts you plan to gear / raid on"
_FEEDBACK_LABEL = "Season feedback (optional)"


def upgrade() -> None:
    op.add_column(
        "app_settings",
        sa.Column(
            "survey_embed_title",
            sa.String(256),
            nullable=False,
            server_default=_EMBED_TITLE,
        ),
    )
    op.add_column(
        "app_settings",
        sa.Column(
            "survey_embed_description",
            sa.Text(),
            nullable=False,
            server_default=_EMBED_DESCRIPTION,
        ),
    )

    questions = op.create_table(
        "survey_questions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("label", sa.String(45), nullable=False),
        sa.Column("placeholder", sa.String(100), nullable=True),
        sa.Column("long", sa.Boolean(), nullable=False),
        sa.Column("required", sa.Boolean(), nullable=False),
    )
    op.bulk_insert(
        questions,
        [
            {
                "sort_order": 1,
                "label": _ALTS_LABEL,
                "placeholder": "Leave blank if none",
                "long": False,
                "required": False,
            },
            {
                "sort_order": 2,
                "label": _FEEDBACK_LABEL,
                "placeholder": (
                    "What did we do well, not so well, and what could we improve? "
                    "As much or as little as you want."
                ),
                "long": True,
                "required": False,
            },
        ],
    )

    op.add_column(
        "season_surveys",
        sa.Column("answers", sa.JSON(), nullable=False, server_default="[]"),
    )
    op.execute(
        sa.text(
            """
            UPDATE season_surveys SET answers = (
                SELECT COALESCE(json_agg(a.obj ORDER BY a.ord), '[]'::json)
                FROM (VALUES
                    (1, CASE WHEN NULLIF(btrim(alts), '') IS NOT NULL
                        THEN json_build_object('question', CAST(:alts AS text),
                                               'answer', alts) END),
                    (2, CASE WHEN NULLIF(btrim(feedback), '') IS NOT NULL
                        THEN json_build_object('question', CAST(:feedback AS text),
                                               'answer', feedback) END)
                ) AS a(ord, obj)
                WHERE a.obj IS NOT NULL
            )
            """
        ).bindparams(alts=_ALTS_LABEL, feedback=_FEEDBACK_LABEL)
    )
    op.drop_column("season_surveys", "alts")
    op.drop_column("season_surveys", "feedback")


def downgrade() -> None:
    op.add_column("season_surveys", sa.Column("alts", sa.String(500), nullable=True))
    op.add_column(
        "season_surveys", sa.Column("feedback", sa.String(2000), nullable=True)
    )
    op.execute(
        sa.text(
            """
            UPDATE season_surveys SET
                alts = LEFT((SELECT e->>'answer' FROM json_array_elements(answers) e
                             WHERE e->>'question' = :alts LIMIT 1), 500),
                feedback = LEFT((SELECT e->>'answer' FROM json_array_elements(answers) e
                                 WHERE e->>'question' = :feedback LIMIT 1), 2000)
            """
        ).bindparams(alts=_ALTS_LABEL, feedback=_FEEDBACK_LABEL)
    )
    op.drop_column("season_surveys", "answers")
    op.drop_table("survey_questions")
    op.drop_column("app_settings", "survey_embed_description")
    op.drop_column("app_settings", "survey_embed_title")
