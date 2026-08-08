"""Gentle Tuesday-morning reminder for raiders who haven't filled all 3 Mythic+ vault slots at
+10 or above this week -- the vault resets Wednesday 6am London (shared/vault.py), so this gives
one last day to fix it before the week's chance is gone.

Runs daily at 8am London (matching the rest of the app's time-of-day scheduling, e.g. the raid-
window poll in bot/cogs/logs.py) rather than a fixed UTC time, so the reminder lands at 8am local
regardless of GMT/BST -- but only actually sends anything on a Tuesday, checked in the loop body
since discord.ext.tasks' `time=` triggers daily with no weekday filter of its own.

Two officer-set overrides on Raider (managed in /settings/'s Vault tab, for a raider who's
decided they're done chasing M+ vault gear this season) change who gets reminded: `vault_mplus_done`
relaxes the check from "3 M+ slots at +10+" to "fewer than OPTIONS_TARGET total vault options
across Raid/M+/World this week" (shared/vault.py:vault_option_count), and `vault_fully_done`
blocks the reminder outright regardless of this week's actual vault state.
"""

import datetime
import logging
import unicodedata

import discord
from discord.ext import commands, tasks
from sqlalchemy import select

from bot.config import settings
from shared.database import AsyncSessionLocal
from shared.models import Raider, WeeklyVault
from shared.vault import (
    LONDON,
    OPTIONS_TARGET,
    current_week_start,
    meets_mplus_requirement,
    vault_option_count,
)

log = logging.getLogger(__name__)

REMINDER_WEEKDAY = 1  # Tuesday
REMINDER_TIME = datetime.time(hour=8, minute=0, tzinfo=LONDON)


def _ascii_lower(name: str) -> str:
    return unicodedata.normalize("NFD", name).encode("ascii", "ignore").decode().lower()


def _target_channel(
    guild: discord.Guild,
    channel_by_name: dict[str, discord.TextChannel],
    raider: Raider,
) -> tuple[discord.TextChannel | None, str]:
    """Resolves where a vault reminder for this raider should go -- same fallback as
    bot/cogs/boes.py:_target_channel: DISCORD_BOE_FALLBACK_CHANNEL_ID (with the raider
    @mentioned, since that channel isn't theirs alone) when they have no personal Feedbacks
    channel, true for some officers whose characters were never set up with one.
    """
    channel = channel_by_name.get(_ascii_lower(raider.character_name))
    if channel is not None:
        return channel, ""
    fallback = (
        guild.get_channel(settings.discord_boe_fallback_channel_id)
        if settings.discord_boe_fallback_channel_id
        else None
    )
    mention = f"<@{raider.discord_id}> " if raider.discord_id else ""
    return fallback, mention


def _reminder_message(raider: Raider, vault: WeeklyVault) -> str | None:
    """The message to send this raider, or None if they shouldn't be reminded at all."""
    if raider.vault_fully_done:
        return None
    if raider.vault_mplus_done:
        if vault_option_count(vault) >= OPTIONS_TARGET:
            return None
        return (
            "Just a friendly reminder: you don't currently have "
            f"{OPTIONS_TARGET} vault options this week."
        )
    if meets_mplus_requirement(vault.mplus_runs or []):
        return None
    return (
        "Just a friendly reminder: you don't currently have all 3 Mythic+ vault "
        "slots filled at a +10 or higher this week."
    )


class VaultReminders(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.reminder_loop.start()

    def cog_unload(self) -> None:
        self.reminder_loop.cancel()

    @tasks.loop(time=REMINDER_TIME)
    async def reminder_loop(self) -> None:
        if datetime.datetime.now(tz=LONDON).weekday() != REMINDER_WEEKDAY:
            return
        await send_vault_reminders(self.bot)

    @reminder_loop.before_loop
    async def before_reminder(self) -> None:
        await self.bot.wait_until_ready()


async def send_vault_reminders(bot: commands.Bot) -> None:
    guild = bot.get_guild(settings.discord_guild_id)
    if guild is None:
        log.warning(
            "Vault reminder run skipped, guild %s not found", settings.discord_guild_id
        )
        return

    channel_by_name = {
        _ascii_lower(ch.name): ch
        for ch in guild.text_channels
        if ch.category and ch.category.name == settings.discord_raider_category
    }

    week_start = current_week_start()
    async with AsyncSessionLocal() as session:
        raiders = list(
            await session.scalars(
                select(Raider).where(
                    Raider.is_active == True,  # noqa: E712
                    Raider.discord_id.is_not(None),
                )
            )
        )
        vaults_by_raider = {
            v.raider_id: v
            for v in await session.scalars(
                select(WeeklyVault).where(WeeklyVault.week_start == week_start)
            )
        }

        sent = 0
        for raider in raiders:
            vault = vaults_by_raider.get(raider.id)
            if vault is None or vault.mplus_reminder_sent:
                continue
            message = _reminder_message(raider, vault)
            if message is None:
                continue

            channel, mention = _target_channel(guild, channel_by_name, raider)
            if channel is None:
                log.warning(
                    "No feedback or fallback channel found for %s, skipping vault reminder",
                    raider.character_name,
                )
                continue

            try:
                await channel.send(f"{mention}{message}")
            except discord.HTTPException as exc:
                log.warning(
                    "Failed to send vault reminder to %s: %s",
                    raider.character_name,
                    exc,
                )
                continue

            vault.mplus_reminder_sent = True
            sent += 1

        await session.commit()

    log.info(
        "Vault reminders: %d raiders checked, %d reminders sent", len(raiders), sent
    )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(VaultReminders(bot))
