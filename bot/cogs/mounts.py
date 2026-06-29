import logging

import discord
import httpx
from discord import app_commands
from discord.ext import commands
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from bot.blizzard import fetch_character_mount_ids, get_token
from bot.checks import is_officer
from shared.database import AsyncSessionLocal
from shared.models import Mount, MountStatus, Raider

log = logging.getLogger(__name__)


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
    """Buttons posted so raiders can record their mount preference."""

    def __init__(self, mount: Mount) -> None:
        super().__init__(timeout=3600)  # poll open for 1 hour
        self.mount = mount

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

        label = "recorded as wanting it" if wants else "recorded as not wanting it"
        await interaction.response.send_message(
            f"Got it, {raider.character_name} — {label}.", ephemeral=True
        )

    @discord.ui.button(label="I want it", style=discord.ButtonStyle.primary)
    async def want(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self._handle(interaction, wants=True)

    @discord.ui.button(label="I don't want it", style=discord.ButtonStyle.secondary)
    async def skip(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self._handle(interaction, wants=False)


class Mounts(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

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
            title=f"{mount.name} — Mount Poll",
            description="Click below to register your preference.",
            color=discord.Color.gold(),
        )
        await interaction.response.send_message(embed=embed, view=MountPollView(mount))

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
