import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from bot.checks import is_officer
from shared.database import AsyncSessionLocal
from shared.models import Mount, MountStatus, Raider


class MountPollView(discord.ui.View):
    """Buttons posted so raiders can record their mount preference."""

    def __init__(self, mount: Mount) -> None:
        super().__init__(timeout=3600)  # poll open for 1 hour
        self.mount = mount

    async def _upsert_status(
        self,
        interaction: discord.Interaction,
        wants: bool,
        has: bool,
    ) -> None:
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
            if status is None:
                status = MountStatus(raider_id=raider.id, mount_id=self.mount.id)
                session.add(status)

            status.wants_mount = wants
            status.has_mount = has
            await session.commit()

        label = (
            "recorded as wanting the mount"
            if wants
            else ("already have it" if has else "passing")
        )
        await interaction.response.send_message(
            f"Got it, {raider.character_name} — {label}.", ephemeral=True
        )

    @discord.ui.button(label="I want it", style=discord.ButtonStyle.primary, emoji="🐉")
    async def want(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self._upsert_status(interaction, wants=True, has=False)

    @discord.ui.button(
        label="Already have it", style=discord.ButtonStyle.secondary, emoji="✅"
    )
    async def have(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self._upsert_status(interaction, wants=False, has=True)

    @discord.ui.button(label="Pass", style=discord.ButtonStyle.secondary, emoji="❌")
    async def skip(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self._upsert_status(interaction, wants=False, has=False)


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
            title=f"🐉 {mount.name} — Mount Poll",
            description=(
                f"**{mount.drops_per_kill} mount(s)** drop per kill.\n"
                "React below to record whether you want it."
            ),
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
                title=f"🐉 {mount.name} — Status",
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
