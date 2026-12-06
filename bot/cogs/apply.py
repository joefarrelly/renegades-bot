import logging
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import select

from bot.checks import is_officer
from shared.app_settings import get_app_settings
from shared.database import AsyncSessionLocal
from shared.models import SeasonSurvey, SurveyQuestion
from shared.season_resolution import current_season
from shared.survey import answer_max_length, snapshot_answers

log = logging.getLogger(__name__)

APPLY_BUTTON_ID = "apply_now"
# Discord rejects an embed field value over 1024 chars; long answers are cut for the officer post
# (the full text is stored and shown on /surveys/).
EMBED_FIELD_VALUE_LIMIT = 1024

WOW_CLASSES = [
    "Death Knight",
    "Demon Hunter",
    "Druid",
    "Evoker",
    "Hunter",
    "Mage",
    "Monk",
    "Paladin",
    "Priest",
    "Rogue",
    "Shaman",
    "Warlock",
    "Warrior",
]

ROLES = ["Tank", "Healer", "Ranged DPS", "Melee DPS"]


class SurveyModal(discord.ui.Modal, title="Season Survey"):
    """Step 2: the built-in name field, then one text input per SurveyQuestion in order."""

    ingame_name = discord.ui.TextInput(
        label="Who are you?",
        placeholder="However you're known in the guild",
        max_length=50,
    )

    def __init__(self, cog: "Apply", questions: list[SurveyQuestion]) -> None:
        super().__init__()
        self._cog = cog
        self._questions = questions
        self._inputs = [_question_input(q) for q in questions]
        for text_input in self._inputs:
            self.add_item(text_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)

        pending = self._cog._pending.pop(interaction.user.id, {})
        if not pending.get("wow_class") or not pending.get("role"):
            await interaction.followup.send(
                "Something went wrong. Please click the button again.",
                ephemeral=True,
            )
            return

        async with AsyncSessionLocal() as session:
            # Stamped automatically (current_season, see shared/season_resolution.py) so
            # /post_season_survey doesn't need a season argument officers would have to remember
            # to pass at the start of each new season.
            season = await current_season(session)
            survey = SeasonSurvey(
                discord_id=str(interaction.user.id),
                discord_username=str(interaction.user),
                discord_display_name=interaction.user.display_name,
                ingame_name=self.ingame_name.value.strip(),
                wow_class=pending["wow_class"],
                role=pending["role"],
                off_specs=pending.get("off_specs") or None,
                answers=snapshot_answers(
                    self._questions, [i.value for i in self._inputs]
                ),
                submitted_at=datetime.now(timezone.utc),
                season_id=season.id if season else None,
            )
            session.add(survey)
            await session.commit()
            await session.refresh(survey)

        await interaction.followup.send(
            "Thanks, your response has been recorded!", ephemeral=True
        )

        await self._cog._post_officer_embed(interaction, survey)


def _question_input(question: SurveyQuestion) -> discord.ui.TextInput:
    return discord.ui.TextInput(
        label=question.label,
        placeholder=question.placeholder,
        style=(
            discord.TextStyle.paragraph if question.long else discord.TextStyle.short
        ),
        required=question.required,
        max_length=answer_max_length(question),
    )


async def _load_questions() -> list[SurveyQuestion]:
    async with AsyncSessionLocal() as session:
        result = await session.scalars(
            select(SurveyQuestion).order_by(SurveyQuestion.sort_order)
        )
        return list(result)


class SurveyStep1View(discord.ui.View):
    """Ephemeral view with class, role, and off-spec dropdowns plus a Continue button.

    Items deliberately have no explicit custom_id: discord.py stores a view sent in reply to a
    component click under message_id=None, keyed by custom_id, so a fixed id would let each new
    user's view replace the previous one and route everyone's picks into the latest view.
    The auto-generated ids are unique per view instance.
    """

    def __init__(self, cog: "Apply") -> None:
        super().__init__(timeout=600)
        self._cog = cog

        self.class_select = discord.ui.Select(
            placeholder="Class you plan to play next season...",
            options=[discord.SelectOption(label=c) for c in WOW_CLASSES],
        )
        self.class_select.callback = self._ack
        self.add_item(self.class_select)

        self.role_select = discord.ui.Select(
            placeholder="Main role you plan to play next season...",
            options=[discord.SelectOption(label=r) for r in ROLES],
        )
        self.role_select.callback = self._ack
        self.add_item(self.role_select)

        self.offspec_select = discord.ui.Select(
            placeholder="Off-specs you can cover next season (optional)...",
            options=[discord.SelectOption(label=r) for r in ROLES],
            min_values=0,
            max_values=len(ROLES),
        )
        self.offspec_select.callback = self._ack
        self.add_item(self.offspec_select)

        continue_btn = discord.ui.Button(
            label="Continue",
            style=discord.ButtonStyle.primary,
        )
        continue_btn.callback = self._continue
        self.add_item(continue_btn)

    async def _ack(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()

    async def _continue(self, interaction: discord.Interaction) -> None:
        wow_class = self.class_select.values[0] if self.class_select.values else None
        role = self.role_select.values[0] if self.role_select.values else None

        if not wow_class:
            await interaction.response.send_message(
                "Please select a class first.", ephemeral=True
            )
            return
        if not role:
            await interaction.response.send_message(
                "Please select a main role first.", ephemeral=True
            )
            return

        off_specs = [r for r in self.offspec_select.values if r != role]
        self._cog._pending[interaction.user.id] = {
            "wow_class": wow_class,
            "role": role,
            "off_specs": ", ".join(off_specs) if off_specs else None,
        }
        questions = await _load_questions()
        await interaction.response.send_modal(SurveyModal(self._cog, questions))


class SurveyView(discord.ui.View):
    """Persistent view for the season survey embed."""

    def __init__(self, cog: "Apply") -> None:
        super().__init__(timeout=None)
        self._cog = cog

    @discord.ui.button(
        label="Fill in survey",
        style=discord.ButtonStyle.primary,
        custom_id=APPLY_BUTTON_ID,
    )
    async def survey_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        async with AsyncSessionLocal() as session:
            app_settings = await get_app_settings(session)
        if not app_settings.survey_responses_enabled:
            await interaction.response.send_message(
                "Survey responses are currently closed.", ephemeral=True
            )
            return
        await interaction.response.send_message(
            "Select the class, main role, and any off-specs you plan to play **next season**, then click **Continue**.",
            view=SurveyStep1View(self._cog),
            ephemeral=True,
        )


class Apply(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._pending: dict[int, dict] = {}

    async def cog_load(self) -> None:
        self.bot.add_view(SurveyView(self))

    @app_commands.command(
        name="post_season_survey",
        description="Post the end-of-season survey embed to this channel",
    )
    @is_officer()
    async def post_season_survey(self, interaction: discord.Interaction) -> None:
        async with AsyncSessionLocal() as session:
            app_settings = await get_app_settings(session)
        embed = discord.Embed(
            title=app_settings.survey_embed_title,
            description=app_settings.survey_embed_description,
            color=discord.Color.gold(),
        )
        await interaction.response.send_message(embed=embed, view=SurveyView(self))

    async def _post_officer_embed(
        self, interaction: discord.Interaction, survey: SeasonSurvey
    ) -> None:
        from bot.config import settings

        if not settings.discord_apply_channel_id:
            return
        channel = interaction.guild and interaction.guild.get_channel(
            settings.discord_apply_channel_id
        )
        if not channel or not isinstance(channel, discord.TextChannel):
            log.warning(
                "DISCORD_APPLY_CHANNEL_ID=%s not found or not a text channel",
                settings.discord_apply_channel_id,
            )
            return

        embed = discord.Embed(
            title=f"Survey response: {survey.ingame_name}",
            color=discord.Color.gold(),
            timestamp=survey.submitted_at,
        )
        embed.add_field(name="Discord", value=f"<@{survey.discord_id}>", inline=True)
        embed.add_field(name="Class", value=survey.wow_class, inline=True)
        embed.add_field(name="Role", value=survey.role, inline=True)
        if survey.off_specs:
            embed.add_field(name="Off-specs", value=survey.off_specs, inline=False)
        for answer in survey.answers:
            embed.add_field(
                name=answer["question"],
                value=answer["answer"][:EMBED_FIELD_VALUE_LIMIT],
                inline=False,
            )
        embed.set_footer(
            text=f"#{survey.id} · {survey.discord_display_name} ({survey.discord_username})"
        )

        await channel.send(embed=embed)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Apply(bot))
