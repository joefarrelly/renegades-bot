"""BoE item tracking: log drops via /boe_looted, notify raiders when sold."""

import logging
import unicodedata
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands, tasks
from sqlalchemy import or_, and_, select
from sqlalchemy.orm import joinedload

from bot.checks import is_officer
from bot.config import settings
from shared.database import AsyncSessionLocal
from shared.models import BoeItem, Raider, Tier

log = logging.getLogger(__name__)

ARMOUR_TYPES = ["cloth", "leather", "mail", "plate", "misc"]
DIFFICULTIES = ["Normal", "Heroic", "Mythic"]
SLOTS = [
    "head",
    "neck",
    "shoulder",
    "back",
    "chest",
    "wrist",
    "hands",
    "waist",
    "legs",
    "feet",
    "finger",
    "trinket",
    "misc",
]


def _ascii_lower(name: str) -> str:
    return unicodedata.normalize("NFD", name).encode("ascii", "ignore").decode().lower()


class Boes(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.notify_loop.start()

    def cog_unload(self) -> None:
        self.notify_loop.cancel()

    def _feedback_channels(
        self, guild: discord.Guild
    ) -> dict[str, discord.TextChannel]:
        return {
            _ascii_lower(ch.name): ch
            for ch in guild.text_channels
            if ch.category and ch.category.name == settings.discord_raider_category
        }

    def _target_channel(
        self,
        guild: discord.Guild,
        channel_by_name: dict[str, discord.TextChannel],
        raider: Raider,
    ) -> tuple[discord.TextChannel | None, str]:
        """Resolves where a BoE notification for this raider should go.

        Falls back to DISCORD_BOE_FALLBACK_CHANNEL_ID (with the raider @mentioned in the
        message, since that channel isn't theirs alone) when they have no personal Feedbacks
        channel -- true for some officers, whose characters were never set up with one.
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

    @app_commands.command(
        name="boe_looted", description="Log a BoE item looted in the raid"
    )
    @app_commands.describe(
        member="Discord member who looted the item",
        difficulty="Raid difficulty",
        armour_type="Item armour type",
        slot="Item slot",
    )
    @app_commands.choices(
        difficulty=[app_commands.Choice(name=d, value=d) for d in DIFFICULTIES],
        armour_type=[
            app_commands.Choice(name=t.capitalize(), value=t) for t in ARMOUR_TYPES
        ],
        slot=[app_commands.Choice(name=s.capitalize(), value=s) for s in SLOTS],
    )
    @is_officer()
    async def boe_looted(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        difficulty: str,
        armour_type: str,
        slot: str,
    ) -> None:
        async with AsyncSessionLocal() as session:
            raider = await session.scalar(
                select(Raider).where(Raider.discord_id == str(member.id))
            )
            if raider is None:
                await interaction.response.send_message(
                    f"{member.mention} isn't linked to a raider. Use `/link_raider` first.",
                    ephemeral=True,
                )
                return

            # Same "newest season" idiom as SeasonSurvey's stamping in bot/cogs/apply.py.
            all_seasons = list(
                await session.scalars(
                    select(Tier.season).distinct().order_by(Tier.season)
                )
            )
            boe = BoeItem(
                raider_id=raider.id,
                armour_type=armour_type,
                slot=slot,
                difficulty=difficulty,
                looted_at=datetime.now(timezone.utc),
                season=all_seasons[-1] if all_seasons else None,
            )
            session.add(boe)
            await session.commit()
            await session.refresh(boe)

        await interaction.response.send_message(
            f"Logged: **{raider.character_name}** looted a {boe.item_label()}.",
            ephemeral=True,
        )

        guild = interaction.guild
        if guild is not None:
            channel, mention = self._target_channel(
                guild, self._feedback_channels(guild), raider
            )
            if channel is not None:
                try:
                    await channel.send(
                        f"{mention}Congrats! Your {boe.item_label()} has been logged."
                        f" It will be sold and you will receive 20% of the sale price once sold."
                    )
                except discord.HTTPException as exc:
                    log.warning(
                        "Failed to post looted notice for %s: %s",
                        raider.character_name,
                        exc,
                    )

    @tasks.loop(minutes=1)
    async def notify_loop(self) -> None:
        async with AsyncSessionLocal() as session:
            pending = list(
                await session.scalars(
                    select(BoeItem)
                    .where(
                        or_(
                            and_(
                                BoeItem.sold_at.is_not(None),
                                BoeItem.notification_sent == False,  # noqa: E712
                            ),
                            and_(
                                BoeItem.gold_traded == True,  # noqa: E712
                                BoeItem.gold_traded_notification_sent == False,  # noqa: E712
                            ),
                            and_(
                                BoeItem.guild_cut_deposited == True,  # noqa: E712
                                BoeItem.guild_cut_deposited_notification_sent.is_(
                                    False
                                ),
                            ),
                        )
                    )
                    .options(joinedload(BoeItem.raider))
                )
            )
            if not pending:
                return

            guild = self.bot.get_guild(settings.discord_guild_id)
            if guild is None:
                return

            channel_by_name = self._feedback_channels(guild)
            fallback_channel = (
                guild.get_channel(settings.discord_boe_fallback_channel_id)
                if settings.discord_boe_fallback_channel_id
                else None
            )

            for boe in pending:
                channel, mention = self._target_channel(
                    guild, channel_by_name, boe.raider
                )

                if boe.sold_at and not boe.notification_sent:
                    if channel is not None:
                        try:
                            await channel.send(
                                f"{mention}Your {boe.item_label()} sold for {boe.sale_amount:,}g"
                                f", you will receive {boe.player_cut():,}g"
                            )
                        except discord.HTTPException as exc:
                            log.warning(
                                "Failed to notify %s about BoE #%d sale: %s",
                                boe.raider.character_name,
                                boe.id,
                                exc,
                            )
                            continue
                    boe.notification_sent = True

                if boe.gold_traded and not boe.gold_traded_notification_sent:
                    if channel is not None:
                        try:
                            await channel.send(
                                f"{mention}Your {boe.player_cut():,}g cut for your {boe.item_label()}"
                                f" has been traded to you in game."
                            )
                        except discord.HTTPException as exc:
                            log.warning(
                                "Failed to notify %s about BoE #%d gold trade: %s",
                                boe.raider.character_name,
                                boe.id,
                                exc,
                            )
                            continue
                    boe.gold_traded_notification_sent = True

                if (
                    boe.guild_cut_deposited
                    and not boe.guild_cut_deposited_notification_sent
                ):
                    # Always the fallback channel, not the raider's own -- this is officer
                    # bookkeeping about the guild's cut, not something the raider needs tagged in.
                    if fallback_channel is not None:
                        try:
                            await fallback_channel.send(
                                f"Deposited {boe.guild_cut():,}g into the guild bank for "
                                f"{boe.raider.character_name}'s {boe.item_label()}."
                            )
                        except discord.HTTPException as exc:
                            log.warning(
                                "Failed to notify guild-cut deposit for BoE #%d: %s",
                                boe.id,
                                exc,
                            )
                            continue
                    boe.guild_cut_deposited_notification_sent = True

            await session.commit()

    @notify_loop.before_loop
    async def before_notify(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Boes(bot))
