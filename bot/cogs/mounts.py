import logging
from datetime import datetime, timedelta, timezone

import discord
import httpx
from discord import app_commands
from discord.ext import commands, tasks
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from bot.blizzard import fetch_character_mount_ids, get_token
from bot.checks import is_officer
from shared.database import AsyncSessionLocal
from shared.models import Mount, MountPoll, MountStatus, Raider

log = logging.getLogger(__name__)

POLL_DURATION = timedelta(days=30)


async def sync_mounts() -> tuple[int, int]:
    """Check character mount collections and mark has_mount for any raider who owns a tracked mount.

    Returns (raiders_checked, statuses_updated).
    """
    async with AsyncSessionLocal() as session:
        mounts = list(
            await session.scalars(
                select(Mount).where(Mount.blizzard_mount_id.is_not(None))
            )
        )
        if not mounts:
            return 0, 0

        raiders = list(
            await session.scalars(
                select(Raider).where(
                    Raider.is_active == True,  # noqa: E712
                    Raider.discord_id.is_not(None),
                )
            )
        )

        try:
            token = await get_token()
        except httpx.HTTPError as exc:
            log.error("Failed to get Blizzard token for mount sync: %s", exc)
            return 0, 0

        updated = 0

        async with httpx.AsyncClient(timeout=15) as client:
            for raider in raiders:
                collected = await fetch_character_mount_ids(
                    client, token, raider.realm_slug, raider.character_name
                )
                for mount in mounts:
                    if mount.blizzard_mount_id not in collected:
                        continue
                    status = await session.scalar(
                        select(MountStatus).where(
                            MountStatus.raider_id == raider.id,
                            MountStatus.mount_id == mount.id,
                        )
                    )
                    if status is None:
                        status = MountStatus(raider_id=raider.id, mount_id=mount.id)
                        session.add(status)
                    if not status.has_mount:
                        status.has_mount = True
                        status.wants_mount = False
                        updated += 1

        await session.commit()

    return len(raiders), updated


class MountPollView(discord.ui.View):
    """Persistent view for mount want/pass polls.

    Uses stable custom_ids so Discord can route button interactions after bot restarts.
    """

    def __init__(self, mount: Mount) -> None:
        super().__init__(timeout=None)
        self.mount = mount

        want_btn = discord.ui.Button(
            label="I want it",
            style=discord.ButtonStyle.primary,
            custom_id=f"mount_want_{mount.id}",
        )
        want_btn.callback = self._want

        skip_btn = discord.ui.Button(
            label="I don't care",
            style=discord.ButtonStyle.secondary,
            custom_id=f"mount_skip_{mount.id}",
        )
        skip_btn.callback = self._skip

        self.add_item(want_btn)
        self.add_item(skip_btn)

    async def _want(self, interaction: discord.Interaction) -> None:
        await self._handle(interaction, wants=True)

    async def _skip(self, interaction: discord.Interaction) -> None:
        await self._handle(interaction, wants=False)

    async def _handle(self, interaction: discord.Interaction, wants: bool) -> None:
        discord_id = str(interaction.user.id)
        async with AsyncSessionLocal() as session:
            raider = await session.scalar(
                select(Raider).where(Raider.discord_id == discord_id)
            )
            if raider is None:
                await interaction.response.send_message(
                    "You're not registered as a raider. Ask an officer to add you.",
                    ephemeral=True,
                )
                return

            status = await session.scalar(
                select(MountStatus).where(
                    MountStatus.raider_id == raider.id,
                    MountStatus.mount_id == self.mount.id,
                )
            )
            if status and status.has_mount:
                await interaction.response.send_message(
                    f"You already have the {self.mount.name}.",
                    ephemeral=True,
                )
                return

            if status is None:
                status = MountStatus(raider_id=raider.id, mount_id=self.mount.id)
                session.add(status)

            status.wants_mount = wants
            await session.commit()

        label = "recorded as wanting it" if wants else "recorded as not caring"
        await interaction.response.send_message(
            f"Got it, {raider.character_name} — {label}.", ephemeral=True
        )


def _closed_view() -> discord.ui.View:
    view = discord.ui.View()
    view.add_item(
        discord.ui.Button(
            label="I want it", style=discord.ButtonStyle.primary, disabled=True
        )
    )
    view.add_item(
        discord.ui.Button(
            label="I don't care", style=discord.ButtonStyle.secondary, disabled=True
        )
    )
    return view


class Mounts(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        async with AsyncSessionLocal() as session:
            now = datetime.now(tz=timezone.utc)
            active = list(
                await session.scalars(
                    select(MountPoll)
                    .where(MountPoll.expires_at > now)
                    .options(selectinload(MountPoll.mount))
                )
            )
            for poll in active:
                self.bot.add_view(MountPollView(poll.mount), message_id=poll.message_id)
        self._expire_polls.start()

    async def cog_unload(self) -> None:
        self._expire_polls.cancel()

    @tasks.loop(hours=1)
    async def _expire_polls(self) -> None:
        async with AsyncSessionLocal() as session:
            now = datetime.now(tz=timezone.utc)
            expired = list(
                await session.scalars(
                    select(MountPoll).where(MountPoll.expires_at <= now)
                )
            )
            for poll in expired:
                channel = self.bot.get_channel(poll.channel_id)
                if channel is None:
                    try:
                        channel = await self.bot.fetch_channel(poll.channel_id)
                    except discord.NotFound:
                        channel = None
                if channel is not None:
                    try:
                        msg = await channel.fetch_message(poll.message_id)  # type: ignore[union-attr]
                        await msg.edit(
                            content=(
                                "This poll has closed. If you haven't responded yet, "
                                "please let us know in your feedback channel."
                            ),
                            view=_closed_view(),
                        )
                    except discord.NotFound:
                        pass
                await session.delete(poll)
            if expired:
                await session.commit()

    @_expire_polls.before_loop
    async def _before_expire(self) -> None:
        await self.bot.wait_until_ready()

    @app_commands.command(
        name="mount_poll", description="Post a mount poll for raiders to vote on"
    )
    @app_commands.describe(mount_name="Name of the mount (partial match ok)")
    @is_officer()
    async def mount_poll(
        self, interaction: discord.Interaction, mount_name: str
    ) -> None:
        async with AsyncSessionLocal() as session:
            mount = await session.scalar(
                select(Mount).where(Mount.name.ilike(f"%{mount_name}%")).limit(1)
            )
            if mount is None:
                await interaction.response.send_message(
                    f"No mount found matching '{mount_name}'. Add one via the admin panel at /setup/.",
                    ephemeral=True,
                )
                return

        embed = discord.Embed(
            title=mount.name,
            description=(
                "We want to see how many rekills we need. If you definitely want it, click "
                "**I want it**. If you aren't bothered whether you end up getting one or not, "
                "click **I don't care**."
            ),
            color=discord.Color.gold(),
        )
        view = MountPollView(mount)
        await interaction.response.send_message(embed=embed, view=view)
        msg = await interaction.original_response()

        expires_at = datetime.now(tz=timezone.utc) + POLL_DURATION
        async with AsyncSessionLocal() as session:
            session.add(
                MountPoll(
                    message_id=msg.id,
                    channel_id=msg.channel.id,
                    mount_id=mount.id,
                    expires_at=expires_at,
                )
            )
            await session.commit()

    @app_commands.command(
        name="mount_status", description="Show mount want/have summary"
    )
    @app_commands.describe(mount_name="Name of the mount (partial match ok)")
    async def mount_status(
        self, interaction: discord.Interaction, mount_name: str
    ) -> None:
        async with AsyncSessionLocal() as session:
            mount = await session.scalar(
                select(Mount)
                .where(Mount.name.ilike(f"%{mount_name}%"))
                .options(
                    selectinload(Mount.raider_statuses).selectinload(MountStatus.raider)
                )
                .limit(1)
            )
            if mount is None:
                await interaction.response.send_message(
                    f"No mount found matching '{mount_name}'.", ephemeral=True
                )
                return

            wanting = [
                s for s in mount.raider_statuses if s.wants_mount and not s.has_mount
            ]
            having = [s for s in mount.raider_statuses if s.has_mount]
            kills_needed = mount.kills_needed()

            want_names = ", ".join(s.raider.character_name for s in wanting) or "Nobody"
            have_names = ", ".join(s.raider.character_name for s in having) or "Nobody"

            embed = discord.Embed(
                title=f"{mount.name} — Status",
                color=discord.Color.blue(),
            )
            embed.add_field(
                name=f"Want it ({len(wanting)})", value=want_names, inline=False
            )
            embed.add_field(
                name=f"Have it ({len(having)})", value=have_names, inline=False
            )
            embed.add_field(
                name="Kills needed",
                value=str(kills_needed) if kills_needed > 0 else "Everyone's sorted!",
                inline=False,
            )
            await interaction.response.send_message(embed=embed)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Mounts(bot))
