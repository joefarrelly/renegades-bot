"""Nightly refresh of cached Raider.discord_tag, separate from the Blizzard/WCL-focused
1am UTC loop in bot/cogs/sync_kills.py since this has nothing to do with that data.
"""

import datetime
import logging

from discord.ext import commands, tasks

from bot.discord_tags import sync_discord_tags
from bot.loop_guard import keep_loop_alive

log = logging.getLogger(__name__)


class SyncDiscordTags(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.sync_loop.start()

    def cog_unload(self) -> None:
        self.sync_loop.cancel()

    @tasks.loop(time=datetime.time(hour=1, minute=10, tzinfo=datetime.timezone.utc))
    @keep_loop_alive("Discord tag sync")
    async def sync_loop(self) -> None:
        checked, updated = await sync_discord_tags(self.bot)
        log.info("Discord tag sync: %d raiders checked, %d updated", checked, updated)

    @sync_loop.before_loop
    async def before_sync(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(SyncDiscordTags(bot))
