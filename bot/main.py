import asyncio
import logging

import discord
from discord.ext import commands

from bot.config import settings

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

COGS = [
    "bot.cogs.apply",
    "bot.cogs.boes",
    "bot.cogs.logs",
    "bot.cogs.mounts",
    "bot.cogs.quiz",
    "bot.cogs.sync_discord_tags",
    "bot.cogs.sync_droptimizer_sims",
    "bot.cogs.sync_kills",
    "bot.cogs.summary",
    "bot.cogs.sync_qe_upgrade_finder",
    "bot.cogs.sync_vault",
    "bot.cogs.vault_reminders",
]


class RenegadesBot(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.members = True
        # Privileged intent: /summary reads historical message text. Must also be enabled in the
        # Discord Developer Portal for both bot applications (prod + dev).
        intents.message_content = True
        super().__init__(command_prefix="!", intents=intents)

    async def setup_hook(self) -> None:
        for cog in COGS:
            await self.load_extension(cog)
        guild = discord.Object(id=settings.discord_guild_id)
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)
        log.info("Slash commands synced to guild %s", settings.discord_guild_id)

    async def on_ready(self) -> None:
        log.info("Logged in as %s (ID: %s)", self.user, self.user.id)

    async def on_app_command_error(
        self,
        interaction: discord.Interaction,
        error: discord.app_commands.AppCommandError,
    ) -> None:
        if isinstance(error, discord.app_commands.CheckFailure):
            await interaction.response.send_message(
                "You don't have permission to use this command.", ephemeral=True
            )
        else:
            raise error


async def main() -> None:
    async with RenegadesBot() as bot:
        await bot.start(settings.discord_token)


if __name__ == "__main__":
    asyncio.run(main())
