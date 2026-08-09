import logging
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands

from bot.checks import is_officer
from shared.app_settings import get_app_settings
from shared.database import AsyncSessionLocal
from shared.models import SeasonSurvey
from shared.season_resolution import current_season

log = logging.getLogger(__name__)

APPLY_BUTTON_ID = "apply_now"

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
    ingame_name = discord.ui.TextInput(
        label="Who are you?",
        placeholder="However you're known in the guild",
        max_length=50,
    )
    alts = discord.ui.TextInput(
        label="Alts you plan to gear / raid on",
        placeholder="Leave blank if none",
        required=False,
        max_length=500,
    )
    feedback = discord.ui.TextInput(
        label="Season feedback (optional)",
        placeholder="What did we do well, not so well, and what could we improve? As much or as little as you want.",
        style=discord.TextStyle.paragraph,
        required=False,
        max_length=2000,
    )

    def __init__(self, cog: "Apply") -> None:
        super().__init__()
        self._cog = cog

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
                alts=self.alts.value.strip() or None,
                feedback=self.feedback.value.strip() or None,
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


class SurveyStep1View(discord.ui.View):
    """Ephemeral view with class, role, and off-spec dropdowns plus a Continue button."""

    def __init__(self, cog: "Apply") -> None:
        super().__init__(timeout=600)
        self._cog = cog

        self.class_select = discord.ui.Select(
            placeholder="Class you plan to play next season...",
            options=[discord.SelectOption(label=c) for c in WOW_CLASSES],
            custom_id="survey_class",
        )
        self.class_select.callback = self._ack
        self.add_item(self.class_select)

        self.role_select = discord.ui.Select(
            placeholder="Main role you plan to play next season...",
            options=[discord.SelectOption(label=r) for r in ROLES],
            custom_id="survey_role",
        )
        self.role_select.callback = self._ack
        self.add_item(self.role_select)

        self.offspec_select = discord.ui.Select(
            placeholder="Off-specs you can cover next season (optional)...",
            options=[discord.SelectOption(label=r) for r in ROLES],
            min_values=0,
            max_values=len(ROLES),
            custom_id="survey_offspecs",
        )
        self.offspec_select.callback = self._ack
        self.add_item(self.offspec_select)

        continue_btn = discord.ui.Button(
            label="Continue",
            style=discord.ButtonStyle.primary,
            custom_id="survey_continue",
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
        await interaction.response.send_modal(SurveyModal(self._cog))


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
        embed = discord.Embed(
            title="End of Season Survey",
            description=(
                "With the tier wrapping up, we want to know what everyone is planning "
                "for next season, as well as get any feedback on how things have gone this time.\n\n"
                "Click the button below to fill it in. Takes about a minute."
            ),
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
        if survey.alts:
            embed.add_field(name="Alts", value=survey.alts, inline=False)
        if survey.feedback:
            embed.add_field(name="Season feedback", value=survey.feedback, inline=False)
        embed.set_footer(
            text=f"#{survey.id} · {survey.discord_display_name} ({survey.discord_username})"
        )

        await channel.send(embed=embed)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Apply(bot))
