"""BoE item tracking: log drops via /boe_looted, notify raiders when sold."""

import logging
from datetime import datetime, time, timezone

import discord
from discord import app_commands
from discord.ext import commands, tasks
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import joinedload

from bot.checks import is_officer
from bot.config import settings
from bot.loop_guard import keep_loop_alive
from shared.database import AsyncSessionLocal
from shared.models import BoeItem, Raider
from shared.season_resolution import current_season
from shared.vault import LONDON

log = logging.getLogger(__name__)

# 19:30 UK, the same evening raiders are normally in voice for raid, so an outstanding payout is
# fresh in mind rather than surfacing days later.
OUTSTANDING_REMINDER_TIME = time(hour=19, minute=30, tzinfo=LONDON)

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

# One colour per lifecycle stage, so a raider scrolling their channel can tell a new drop from a
# sale from a payout at a glance.
LOOTED_COLOUR = 0xA335EE  # WoW epic-quality purple
SOLD_COLOUR = 0xE0A030
PAID_COLOUR = 0x2ECC71
DEPOSITED_COLOUR = 0x3498DB
OUTSTANDING_COLOUR = 0xE67E22
# Discord's embed description limit.
EMBED_DESCRIPTION_LIMIT = 4096


def _item_title(boe: BoeItem) -> str:
    """`item_label()` title-cased for an embed heading ("Heroic Plate Chest BoE"); plain
    `.title()` would mangle "BoE" into "Boe"."""
    words = [boe.difficulty, boe.slot]
    if boe.armour_type != "misc":
        words.insert(1, boe.armour_type)
    return " ".join(word.capitalize() for word in words) + " BoE"


def looted_embed(boe: BoeItem) -> discord.Embed:
    return discord.Embed(
        title=f"{_item_title(boe)} logged",
        description="It will be sold and you will receive 20% of the sale price once sold.",
        colour=LOOTED_COLOUR,
    )


def sold_embed(boe: BoeItem) -> discord.Embed:
    return discord.Embed(
        title=f"{_item_title(boe)} sold",
        description=(
            f"Sold for {boe.sale_amount:,}g. You will receive {boe.player_cut():,}g."
        ),
        colour=SOLD_COLOUR,
    )


def paid_embed(boe: BoeItem) -> discord.Embed:
    return discord.Embed(
        title=f"{_item_title(boe)} cut paid",
        description=f"Your {boe.player_cut():,}g cut has been traded to you in game.",
        colour=PAID_COLOUR,
    )


def deposited_embed(boe: BoeItem) -> discord.Embed:
    return discord.Embed(
        title=f"{_item_title(boe)} guild cut deposited",
        description=(
            f"Deposited {boe.guild_cut():,}g into the guild bank for "
            f"{boe.raider.character_name}."
        ),
        colour=DEPOSITED_COLOUR,
    )


def _more_line(count: int) -> str:
    return f"\n\n+{count} more on /boes/"


def outstanding_embed(outstanding: list[BoeItem]) -> discord.Embed:
    """The nightly officer DM listing every sold BoE still owing a player payout and/or guild
    bank deposit. Blocks that would push the description past Discord's limit are dropped and
    counted in a trailing "+N more" line instead, rather than failing the whole send.
    """
    blocks = []
    for boe in outstanding:
        owing = []
        if not boe.gold_traded:
            owing.append(f"pay {boe.raider.character_name} {boe.player_cut():,}g")
        if not boe.guild_cut_deposited:
            owing.append(f"deposit {boe.guild_cut():,}g to gbank")
        owing_lines = "\n".join(f"🔸 {o}" for o in owing)
        blocks.append(
            f"**{boe.raider.character_name}**: {_item_title(boe)} "
            f"(sold **{boe.sale_amount:,}g**)\n{owing_lines}"
        )

    description = ""
    for shown, block in enumerate(blocks):
        candidate = f"{description}\n\n{block}" if description else block
        left_after = len(blocks) - shown - 1
        reserve = len(_more_line(left_after)) if left_after else 0
        if len(candidate) + reserve > EMBED_DESCRIPTION_LIMIT:
            description = (description + _more_line(len(blocks) - shown)).strip()
            break
        description = candidate
    return discord.Embed(
        title=f"\U0001fa99 Outstanding BoE payouts ({len(outstanding)})",
        description=description,
        colour=OUTSTANDING_COLOUR,
    )


class Boes(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.notify_loop.start()
        self.outstanding_loop.start()

    def cog_unload(self) -> None:
        self.notify_loop.cancel()
        self.outstanding_loop.cancel()

    def _target_channel(
        self,
        guild: discord.Guild,
        raider: Raider,
    ) -> tuple[discord.TextChannel | None, str]:
        """Resolves where a BoE notification for this raider should go.

        Uses the channel id stamped onto `Raider.feedback_channel_id` at link time (rather than
        matching channel name against character_name, which breaks for a channel named after an
        alt/nickname). Falls back to DISCORD_BOE_FALLBACK_CHANNEL_ID (with the raider @mentioned
        in the message, since that channel isn't theirs alone) when they have no personal
        Feedbacks channel on record: true for some officers, whose characters were never set up
        with one.
        """
        channel = (
            guild.get_channel(int(raider.feedback_channel_id))
            if raider.feedback_channel_id
            else None
        )
        if channel is not None:
            return channel, ""
        fallback = (
            guild.get_channel(settings.discord_boe_fallback_channel_id)
            if settings.discord_boe_fallback_channel_id
            else None
        )
        mention = f"<@{raider.discord_id}>" if raider.discord_id else ""
        return fallback, mention

    @app_commands.command(
        name="boe_looted", description="Log a BoE item looted in the raid"
    )
    @app_commands.describe(
        member="Discord member who looted the item",
        difficulty="Raid difficulty",
        armour_type="Item armour type",
        slot="Item slot",
        notes="Optional: rolled stats/tertiary, for officer bookkeeping only (never posted to Discord)",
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
        notes: str | None = None,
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

            # Same current-season idiom as SeasonSurvey's stamping in bot/cogs/apply.py.
            season = await current_season(session)
            boe = BoeItem(
                raider_id=raider.id,
                armour_type=armour_type,
                slot=slot,
                difficulty=difficulty,
                notes=notes.strip()[:200] if notes and notes.strip() else None,
                looted_at=datetime.now(timezone.utc),
                season_id=season.id if season else None,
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
            channel, mention = self._target_channel(guild, raider)
            if channel is not None:
                try:
                    await channel.send(mention or None, embed=looted_embed(boe))
                except discord.HTTPException as exc:
                    log.warning(
                        "Failed to post looted notice for %s: %s",
                        raider.character_name,
                        exc,
                    )

    @tasks.loop(minutes=1)
    @keep_loop_alive("BoE notification")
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

            fallback_channel = (
                guild.get_channel(settings.discord_boe_fallback_channel_id)
                if settings.discord_boe_fallback_channel_id
                else None
            )

            for boe in pending:
                channel, mention = self._target_channel(guild, boe.raider)

                if boe.sold_at and not boe.notification_sent:
                    if channel is not None:
                        try:
                            await channel.send(mention or None, embed=sold_embed(boe))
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
                            await channel.send(mention or None, embed=paid_embed(boe))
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
                    # Always the fallback channel, not the raider's own: this is officer
                    # bookkeeping about the guild's cut, not something the raider needs tagged in.
                    if fallback_channel is not None:
                        try:
                            await fallback_channel.send(embed=deposited_embed(boe))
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

    @tasks.loop(time=OUTSTANDING_REMINDER_TIME)
    @keep_loop_alive("Outstanding BoE reminder")
    async def outstanding_loop(self) -> None:
        if not settings.discord_boe_outstanding_reminder_user_id:
            return

        async with AsyncSessionLocal() as session:
            outstanding = list(
                await session.scalars(
                    select(BoeItem)
                    .where(
                        BoeItem.sold_at.is_not(None),
                        or_(
                            BoeItem.gold_traded == False,  # noqa: E712
                            BoeItem.guild_cut_deposited == False,  # noqa: E712
                        ),
                    )
                    .options(joinedload(BoeItem.raider))
                    .order_by(BoeItem.sold_at)
                )
            )

        if not outstanding:
            return

        try:
            user = await self.bot.fetch_user(
                settings.discord_boe_outstanding_reminder_user_id
            )
            await user.send(embed=outstanding_embed(outstanding))
        except discord.HTTPException as exc:
            log.warning("Failed to DM outstanding BoE reminder: %s", exc)

    @outstanding_loop.before_loop
    async def before_outstanding(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Boes(bot))
