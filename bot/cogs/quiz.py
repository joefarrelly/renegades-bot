"""Records answers to /quiz/'s live Discord quizzes.

The web process posts and edits every quiz message itself over Discord's REST API
(web/routers/quiz.py), so this cog never sends anything to the channel: it only handles the
answer-button clicks, which Discord routes to this gateway connection because both processes use
the same bot application. Buttons are `DynamicItem`s matched on their custom_id rather than a
registered persistent View per message, so clicks keep working across bot restarts with no
per-quiz re-registration step:

- `quiz:<question id>:<option index>`: a multiple-choice answer, recorded straight away.
- `quiz:<question id>:text`: opens a modal for a free-text answer, prefilled with the player's
  earlier answer if they're editing it. A modal left open across a bot restart is lost (Discord
  shows "interaction failed" on submit); clicking Answer again reopens it.

Re-answering while the question is open overwrites the earlier answer (upsert on question +
Discord id), so a misclick or typo can be corrected; every reply is ephemeral so nobody else sees
anyone's answer.
"""

import re
from datetime import datetime, timezone

import discord
from discord.ext import commands
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from shared.database import AsyncSessionLocal
from shared.models import QuizAnswer, QuizQuestion
from shared.quiz import CHOICE, TEXT, option_letter

TEXT_ANSWER_MAX_LENGTH = 1000
CHANGE_HINT = "You can change it until the question closes."


async def _open_question(
    session: AsyncSession, question_id: int, kind: str
) -> QuizQuestion | str:
    """The question if it's open for `kind` answers, else the ephemeral rejection text.

    The row is read `FOR SHARE`, so /quiz/'s close (an UPDATE of `closed_at`) waits for an
    in-flight answer to commit rather than racing it: an answer is either in before the close
    or sees `closed_at` and is rejected, never written after the reveal. A kind mismatch is only
    reachable via a forged custom_id.
    """
    question = await session.get(
        QuizQuestion, question_id, with_for_update={"read": True}
    )
    if question is None or question.posted_at is None or question.kind != kind:
        return "This quiz question no longer exists."
    if question.closed_at is not None:
        return "Too late, this question is closed."
    return question


async def _upsert_answer(
    session: AsyncSession,
    question_id: int,
    user: discord.abc.User,
    choice_index: int | None = None,
    text_answer: str | None = None,
) -> None:
    stmt = insert(QuizAnswer).values(
        question_id=question_id,
        discord_id=str(user.id),
        discord_display_name=user.display_name[:100],
        choice_index=choice_index,
        text_answer=text_answer,
        answered_at=datetime.now(timezone.utc),
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=["question_id", "discord_id"],
        set_={
            "choice_index": stmt.excluded.choice_index,
            "text_answer": stmt.excluded.text_answer,
            "discord_display_name": stmt.excluded.discord_display_name,
            "answered_at": stmt.excluded.answered_at,
        },
    )
    await session.execute(stmt)
    await session.commit()


async def record_choice(
    session: AsyncSession, question_id: int, choice_index: int, user: discord.abc.User
) -> str:
    """Upsert `user`'s multiple-choice answer and return the ephemeral reply text."""
    question = await _open_question(session, question_id, CHOICE)
    if isinstance(question, str):
        return question
    if not 0 <= choice_index < len(question.options):
        return "That isn't one of this question's options."
    await _upsert_answer(session, question_id, user, choice_index=choice_index)
    return f"Answer recorded: **{option_letter(choice_index)}**. {CHANGE_HINT}"


async def record_text(
    session: AsyncSession, question_id: int, text: str, user: discord.abc.User
) -> str:
    """Upsert `user`'s free-text answer and return the ephemeral reply text."""
    question = await _open_question(session, question_id, TEXT)
    if isinstance(question, str):
        return question
    text = text.strip()
    if not text:
        return "Your answer was empty, so nothing was recorded."
    await _upsert_answer(
        session, question_id, user, text_answer=text[:TEXT_ANSWER_MAX_LENGTH]
    )
    return f"Answer recorded. {CHANGE_HINT}"


async def existing_text_answer(
    session: AsyncSession, question_id: int, user: discord.abc.User
) -> str | None:
    return await session.scalar(
        select(QuizAnswer.text_answer).where(
            QuizAnswer.question_id == question_id,
            QuizAnswer.discord_id == str(user.id),
        )
    )


class QuizChoiceButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"quiz:(?P<question_id>\d+):(?P<choice>\d+)",
):
    def __init__(self, question_id: int, choice_index: int) -> None:
        super().__init__(
            discord.ui.Button(
                label=option_letter(choice_index),
                custom_id=f"quiz:{question_id}:{choice_index}",
            )
        )
        self.question_id = question_id
        self.choice_index = choice_index

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> "QuizChoiceButton":
        return cls(int(match["question_id"]), int(match["choice"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        async with AsyncSessionLocal() as session:
            reply = await record_choice(
                session, self.question_id, self.choice_index, interaction.user
            )
        await interaction.response.send_message(reply, ephemeral=True)


class QuizTextModal(discord.ui.Modal, title="Your answer"):
    def __init__(self, question: QuizQuestion, current: str | None) -> None:
        super().__init__()
        self.question_id = question.id
        self.answer = discord.ui.TextInput(
            label="Answer",
            style=discord.TextStyle.paragraph,
            placeholder=question.text[:100],
            default=current,
            max_length=TEXT_ANSWER_MAX_LENGTH,
        )
        self.add_item(self.answer)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        async with AsyncSessionLocal() as session:
            reply = await record_text(
                session, self.question_id, self.answer.value, interaction.user
            )
        await interaction.response.send_message(reply, ephemeral=True)


class QuizTextButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"quiz:(?P<question_id>\d+):text",
):
    def __init__(self, question_id: int) -> None:
        super().__init__(
            discord.ui.Button(label="Answer", custom_id=f"quiz:{question_id}:text")
        )
        self.question_id = question_id

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> "QuizTextButton":
        return cls(int(match["question_id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        async with AsyncSessionLocal() as session:
            question = await _open_question(session, self.question_id, TEXT)
            if isinstance(question, str):
                await interaction.response.send_message(question, ephemeral=True)
                return
            current = await existing_text_answer(
                session, self.question_id, interaction.user
            )
        await interaction.response.send_modal(QuizTextModal(question, current))


class Quiz(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.bot.add_dynamic_items(QuizChoiceButton, QuizTextButton)

    async def cog_unload(self) -> None:
        self.bot.remove_dynamic_items(QuizChoiceButton, QuizTextButton)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Quiz(bot))
