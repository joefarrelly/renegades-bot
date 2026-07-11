"""Refreshes cached Raider.discord_tag from the bot's own gateway guild member cache -- no
Discord REST calls needed here, unlike web/discord_client.py, since the bot already keeps a
full member cache (intents.members = True in bot/main.py).
"""

import logging

from discord.ext import commands
from sqlalchemy import select

from bot.config import settings
from shared.database import AsyncSessionLocal
from shared.models import Raider

log = logging.getLogger(__name__)


def _member_tag(member) -> str:
    if member.discriminator != "0":
        return f"{member.name}#{member.discriminator}"
    return member.name


async def sync_discord_tags(bot: commands.Bot) -> tuple[int, int]:
    """Refresh Raider.discord_tag for every linked raider. Returns (checked, updated)."""
    guild = bot.get_guild(settings.discord_guild_id)
    if guild is None:
        log.warning(
            "Discord tag sync skipped: bot is not in guild %s",
            settings.discord_guild_id,
        )
        return 0, 0

    async with AsyncSessionLocal() as session:
        raiders = list(
            await session.scalars(select(Raider).where(Raider.discord_id.is_not(None)))
        )
        updated = 0
        for raider in raiders:
            member = guild.get_member(int(raider.discord_id))
            if member is None:
                continue
            tag = _member_tag(member)
            if raider.discord_tag != tag:
                raider.discord_tag = tag
                updated += 1
        await session.commit()

    return len(raiders), updated
