"""Gentle Tuesday-morning reminder for raiders who haven't filled all 3 Mythic+ vault slots at
+10 or above this week: the vault resets Wednesday 6am London (shared/vault.py), so this gives
one last day to fix it before the week's chance is gone.

Runs daily at 8am London (matching the rest of the app's time-of-day scheduling, e.g. the raid-
window poll in bot/cogs/logs.py) rather than a fixed UTC time, so the reminder lands at 8am local
regardless of GMT/BST: but only actually sends anything on a Tuesday, checked in the loop body
since discord.ext.tasks' `time=` triggers daily with no weekday filter of its own.

Two officer-set overrides on Raider (managed in /settings/'s Vault tab, for a raider who's
decided they're done chasing M+ vault gear this season) change who gets reminded: `vault_mplus_done`
relaxes the check from the M+-specific bar to "fewer than OPTIONS_TARGET total vault options
across Raid/M+/World this week" (shared/vault.py:vault_option_count), and `vault_fully_done`
blocks the reminder outright regardless of this week's actual vault state.

The M+-specific bar itself (how many of the 3 slots, at what point does the requirement drop to
"off" for everyone) is officer-editable via AppSetting.vault_mplus_slots_required, not a code
constant: /settings/'s Vault tab. All three reminder messages are also stored on AppSetting and
formatted with str.format() against the placeholders documented on AppSetting itself
(shared/models.py), so wording can change without a redeploy.

A third, independent check rides along in the same weekly message: whether this raider has
capped this week's Myth Track crests (shared/vault.py:crest_target). Unlike the M+/options
check above, this one ignores both `vault_fully_done` and `vault_mplus_done` -- those overrides
are specifically about being done chasing M+ vault gear, not about crest catch-up, which is a
separate weekly currency -- so a raider who's fully done with vault but still short on crests
gets a message about just that. It has its own override instead, `vault_crests_done` (same
/settings/'s Vault tab), for a raider who's decided they're done chasing crests this season, and
stops for everyone once the season's crest cap is lifted (`Season.crests_uncapped_date`).
When both checks have something to say, the crest sentence is appended onto the vault message
rather than sent separately, to avoid double-pinging.
"""

import datetime
import logging

import discord
from discord.ext import commands, tasks
from sqlalchemy import func, select

from bot.config import settings
from bot.loop_guard import keep_loop_alive
from shared.app_settings import get_app_settings
from shared.database import AsyncSessionLocal
from shared.models import AppSetting, Raider, WeeklyVault
from shared.season_resolution import current_season
from shared.vault import (
    LONDON,
    MYTH_CREST_UNCAPPED_BONUS,
    OPTIONS_TARGET,
    crest_target,
    crests_uncapped,
    current_week_start,
    meets_mplus_requirement,
    mplus_runs_required,
    qualifying_mplus_run_count,
    season_week_number,
    slots_filled,
    vault_option_count,
    vault_row_progress,
)

log = logging.getLogger(__name__)

REMINDER_WEEKDAY = 1  # Tuesday
REMINDER_TIME = datetime.time(hour=8, minute=0, tzinfo=LONDON)


def _target_channel(
    guild: discord.Guild,
    raider: Raider,
) -> tuple[discord.TextChannel | None, str]:
    """Resolves where a vault reminder for this raider should go: same fallback as
    bot/cogs/boes.py:_target_channel: DISCORD_BOE_FALLBACK_CHANNEL_ID when they have no personal
    Feedbacks channel on record, true for some officers whose characters were never set up with
    one. Uses `Raider.feedback_channel_id`, stamped at link time, rather than matching channel
    name against character_name, which breaks for a channel named after an alt/nickname.

    The raider is @mentioned either way, not just in the shared fallback channel: even in their
    own Feedbacks channel, an unmentioned message is easy to miss among older messages and won't
    trigger a push notification the way a real mention does.
    """
    mention = f"<@{raider.discord_id}>" if raider.discord_id else ""
    channel = (
        guild.get_channel(int(raider.feedback_channel_id))
        if raider.feedback_channel_id
        else None
    )
    if channel is not None:
        return channel, mention
    fallback = (
        guild.get_channel(settings.discord_boe_fallback_channel_id)
        if settings.discord_boe_fallback_channel_id
        else None
    )
    return fallback, mention


def _vault_slot_message(
    raider: Raider, vault: WeeklyVault, app_settings: AppSetting
) -> str | None:
    """The M+-slot/vault-options portion of the reminder, or None if this raider clears that bar
    (or has an officer override switching it off). Subject to `vault_fully_done`/
    `vault_mplus_done`, unlike `_crest_message` below.
    """
    if raider.vault_fully_done:
        return None
    if raider.vault_mplus_done:
        options_done = vault_option_count(vault)
        if options_done >= OPTIONS_TARGET:
            return None
        return app_settings.vault_options_reminder_message.format(
            options_target=OPTIONS_TARGET,
            options_done=options_done,
            options_missing=OPTIONS_TARGET - options_done,
        )
    slots_required = app_settings.vault_mplus_slots_required
    mplus_runs = vault.mplus_runs or []
    dungeon_clears = vault.dungeon_clears or []
    if meets_mplus_requirement(mplus_runs, dungeon_clears, slots_required):
        return None
    mplus_done = qualifying_mplus_run_count(mplus_runs)
    mplus_required = mplus_runs_required(slots_required)
    return app_settings.vault_mplus_reminder_message.format(
        mplus_slots_required=slots_required,
        mplus_done=mplus_done,
        mplus_required=mplus_required,
        mplus_missing=max(0, mplus_required - mplus_done),
    )


def _crest_message(
    raider: Raider,
    vault: WeeklyVault,
    season_week: int | None,
    app_settings: AppSetting,
    crests_uncapped: bool,
) -> str | None:
    """The Myth Track crest-cap portion of the reminder, or None when this raider has opted out
    via `vault_crests_done`, the season's crest cap has been lifted (`crests_uncapped`, see
    shared/vault.py), this week's season number or this raider's crest total hasn't synced yet,
    or they're already capped. Deliberately ignores `Raider.vault_fully_done`/
    `vault_mplus_done`: those are about being done chasing M+ vault gear, not crest catch-up,
    which is a separate weekly currency with its own override (see module docstring).
    """
    if raider.vault_crests_done or crests_uncapped:
        return None
    if season_week is None or vault.myth_crests_earned is None:
        return None
    target = crest_target(season_week, MYTH_CREST_UNCAPPED_BONUS)
    missing = target - vault.myth_crests_earned
    if missing <= 0:
        return None
    return app_settings.vault_crest_reminder_message.format(myth_missing=missing)


def _reminder_message(
    raider: Raider,
    vault: WeeklyVault,
    app_settings: AppSetting,
    season_week: int | None = None,
    crests_uncapped: bool = False,
) -> str | None:
    """The message to send this raider, or None if they shouldn't be reminded at all: the
    vault-slot message and the crest message combined when both fire, whichever one fires alone
    otherwise, or None if neither does.
    """
    vault_message = _vault_slot_message(raider, vault, app_settings)
    crest_message = _crest_message(
        raider, vault, season_week, app_settings, crests_uncapped
    )
    if vault_message and crest_message:
        return f"{vault_message} {crest_message}"
    return vault_message or crest_message


FILLED_SLOT = "\U0001f7e9"  # green square
EMPTY_SLOT = "⬜"  # white square: reads as light grey in Discord's dark theme
REMINDER_EMBED_TITLE = "Weekly vault reminder"
REMINDER_EMBED_COLOUR = 0xE0A030
UNTRACKED_WORLD_FOOTER = (
    "Zone Events and Special Assignments are not tracked, so World may read low."
)


def _reminder_embed(
    raider: Raider, vault: WeeklyVault, app_settings: AppSetting, message: str
) -> discord.Embed:
    """The whole reminder as an embed, `message` as its description. The @mention goes in the
    message content instead (see send_vault_reminders), since a mention inside an embed doesn't
    notify anyone.

    When the options message is firing, Raid/Dungeon/World progress fields are added so a raider
    short on options can see which row is closest to its next slot, plus a footer naming the
    World activities we can't track, since a raider comparing against their in-game vault is
    otherwise left wondering why World reads low. The title links to the public /vault/ page
    (web/routers/public_vault.py), where everyone's progress sits side by side. Each field reads "count/next threshold": no
    row can be full here, since one full row is already OPTIONS_TARGET slots and the options
    message only fires below that.
    """
    embed = discord.Embed(
        title=REMINDER_EMBED_TITLE,
        description=message,
        colour=REMINDER_EMBED_COLOUR,
        url=f"{settings.base_url}/vault/",
    )
    # A non-None vault message for a vault_mplus_done raider is always the options message.
    if not raider.vault_mplus_done or not _vault_slot_message(
        raider, vault, app_settings
    ):
        return embed
    for name, count, thresholds in vault_row_progress(vault):
        filled = slots_filled(count, thresholds)
        pips = " ".join(
            [FILLED_SLOT] * filled + [EMPTY_SLOT] * (len(thresholds) - filled)
        )
        embed.add_field(
            name=name,
            value=f"{pips}\n{count}/{thresholds[filled]} to next slot",
            inline=True,
        )
    embed.set_footer(text=UNTRACKED_WORLD_FOOTER)
    return embed


class VaultReminders(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.reminder_loop.start()

    def cog_unload(self) -> None:
        self.reminder_loop.cancel()

    @tasks.loop(time=REMINDER_TIME)
    @keep_loop_alive("Vault reminder")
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

    week_start = current_week_start()
    async with AsyncSessionLocal() as session:
        app_settings = await get_app_settings(session)
        season = await current_season(session)
        first_season_week = (
            await session.scalar(
                select(func.min(WeeklyVault.week_start)).where(
                    WeeklyVault.season_id == season.id
                )
            )
            if season is not None
            else None
        )
        season_week = season_week_number(week_start, first_season_week, season)
        uncapped = crests_uncapped(week_start, season)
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
            message = _reminder_message(
                raider, vault, app_settings, season_week, uncapped
            )
            if message is None:
                continue

            channel, mention = _target_channel(guild, raider)
            if channel is None:
                log.warning(
                    "No feedback or fallback channel found for %s, skipping vault reminder",
                    raider.character_name,
                )
                continue

            try:
                await channel.send(
                    mention or None,
                    embed=_reminder_embed(raider, vault, app_settings, message),
                )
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
