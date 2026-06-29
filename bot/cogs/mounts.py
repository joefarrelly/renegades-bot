import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from shared.database import AsyncSessionLocal
from shared.models import Boss, BossKill, Mount, MountStatus, Raider


class MountPollView(discord.ui.View):
    """Buttons posted after a boss kill so raiders can record their mount preference."""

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
        name="mount_poll", description="Post a mount poll after a boss kill"
    )
    @app_commands.describe(boss_name="Name of the boss killed (partial match ok)")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def mount_poll(
        self, interaction: discord.Interaction, boss_name: str
    ) -> None:
        async with AsyncSessionLocal() as session:
            boss = await session.scalar(
                select(Boss)
                .where(Boss.name.ilike(f"%{boss_name}%"))
                .options(selectinload(Boss.mounts))
                .limit(1)
            )
            if boss is None:
                await interaction.response.send_message(
                    f"No boss found matching '{boss_name}'.", ephemeral=True
                )
                return

            if not boss.mounts:
                await interaction.response.send_message(
                    f"{boss.name} has no mounts configured. Add one via the admin panel.",
                    ephemeral=True,
                )
                return

            kill = BossKill(boss_id=boss.id)
            session.add(kill)
            await session.commit()

        mount = boss.mounts[0]
        embed = discord.Embed(
            title=f"🐉 {mount.name} — Mount Poll",
            description=(
                f"We just killed **{boss.name}**!\n\n"
                f"**{mount.drops_per_kill} mount(s)** drop per kill.\n"
                "React below to record whether you want it."
            ),
            color=discord.Color.gold(),
        )
        await interaction.response.send_message(embed=embed, view=MountPollView(mount))

    @app_commands.command(
        name="mount_status", description="Show mount want/have summary for a boss"
    )
    @app_commands.describe(boss_name="Name of the boss (partial match ok)")
    async def mount_status(
        self, interaction: discord.Interaction, boss_name: str
    ) -> None:
        async with AsyncSessionLocal() as session:
            boss = await session.scalar(
                select(Boss)
                .where(Boss.name.ilike(f"%{boss_name}%"))
                .options(
                    selectinload(Boss.mounts)
                    .selectinload(Mount.raider_statuses)
                    .selectinload(MountStatus.raider)
                )
                .limit(1)
            )
            if boss is None or not boss.mounts:
                await interaction.response.send_message(
                    f"No boss/mount found matching '{boss_name}'.", ephemeral=True
                )
                return

            mount = boss.mounts[0]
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
