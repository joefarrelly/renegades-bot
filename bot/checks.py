import discord
from discord import app_commands

from bot.config import settings


def is_officer() -> app_commands.check:
    """Restricts a slash command to members with an officer role."""

    async def predicate(interaction: discord.Interaction) -> bool:
        officer_ids = settings.officer_role_id_set()
        if not officer_ids:
            # No roles configured — fall back to manage_guild permission
            return interaction.user.guild_permissions.manage_guild
        return any(r.id in officer_ids for r in interaction.user.roles)

    return app_commands.check(predicate)
