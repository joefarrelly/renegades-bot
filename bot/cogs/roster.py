import logging
import unicodedata
from base64 import b64encode

import discord
import httpx
from discord import app_commands
from discord.ext import commands
from sqlalchemy import select

from bot.checks import is_officer
from bot.config import settings
from shared.class_data import CLASS_DEFAULT_ROLE
from shared.database import AsyncSessionLocal
from shared.models import Raider

log = logging.getLogger(__name__)

BNET_TOKEN_URL = "https://oauth.battle.net/token"
BNET_ROSTER_URL = (
    "https://{region}.api.blizzard.com/data/wow/guild/{realm}/{guild}/roster"
    "?namespace=profile-{region}&locale=en_US"
)

# Blizzard class IDs → display names
BNET_CLASS_NAMES: dict[int, str] = {
    1: "Warrior",
    2: "Paladin",
    3: "Hunter",
    4: "Rogue",
    5: "Priest",
    6: "Death Knight",
    7: "Shaman",
    8: "Mage",
    9: "Warlock",
    10: "Monk",
    11: "Druid",
    12: "Demon Hunter",
    13: "Evoker",
}


async def _get_bnet_token() -> str:
    credentials = b64encode(
        f"{settings.bnet_client_id}:{settings.bnet_client_secret}".encode()
    ).decode()
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            BNET_TOKEN_URL,
            headers={"Authorization": f"Basic {credentials}"},
            data={"grant_type": "client_credentials"},
        )
        resp.raise_for_status()
        return resp.json()["access_token"]


async def _fetch_guild_roster(token: str) -> list[dict]:
    url = BNET_ROSTER_URL.format(
        region=settings.bnet_region,
        realm=settings.bnet_realm_slug,
        guild=settings.bnet_guild_slug,
    )
    async with httpx.AsyncClient() as client:
        resp = await client.get(url, headers={"Authorization": f"Bearer {token}"})
        resp.raise_for_status()
        return resp.json().get("members", [])


def _parse_member(member: dict) -> dict | None:
    """Extract the fields we care about from a roster member entry."""
    char = member.get("character", {})
    name = char.get("name")
    realm = char.get("realm", {}).get("slug")
    rank = member.get("rank")
    class_id = char.get("playable_class", {}).get("id")
    if not name or realm is None or rank is None:
        return None
    return {
        "character_name": name,
        "realm_slug": realm,
        "bnet_rank": rank,
        "wow_class": BNET_CLASS_NAMES.get(class_id, "Unknown"),
    }


def _ascii_lower(name: str) -> str:
    """Strip diacritics and lowercase — used to match channel names to characters."""
    return unicodedata.normalize("NFD", name).encode("ascii", "ignore").decode().lower()


class Roster(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(
        name="sync_roster",
        description="Pull guild roster from Battle.net and auto-link Discord users via channels",
    )
    @is_officer()
    async def sync_roster(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)

        try:
            token = await _get_bnet_token()
            members = await _fetch_guild_roster(token)
        except httpx.HTTPError as exc:
            await interaction.followup.send(
                f"Battle.net API error: {exc}", ephemeral=True
            )
            return

        parsed = [m for raw in members if (m := _parse_member(raw))]
        if not parsed:
            await interaction.followup.send(
                "No members returned from Battle.net.", ephemeral=True
            )
            return

        async with AsyncSessionLocal() as session:
            upserted = 0
            for data in parsed:
                raider = await session.scalar(
                    select(Raider).where(
                        Raider.character_name == data["character_name"]
                    )
                )
                if raider is None:
                    raider = Raider(
                        **data,
                        role=CLASS_DEFAULT_ROLE.get(data["wow_class"], "ranged"),
                    )
                    session.add(raider)
                else:
                    raider.realm_slug = data["realm_slug"]
                    raider.bnet_rank = data["bnet_rank"]
                    raider.wow_class = data["wow_class"]
                    raider.is_active = True
                upserted += 1
            await session.commit()

        linked, skipped = await self._link_via_channels(interaction.guild)

        msg = (
            f"Synced **{upserted}** characters from Battle.net.\n"
            f"Linked **{linked}** Discord accounts via channel names."
        )
        if skipped:
            msg += f"\nSkipped **{skipped}** channel{'s' if skipped != 1 else ''} — Discord ID already locked to a different character."
        await interaction.followup.send(msg, ephemeral=True)

    async def _link_via_channels(self, guild: discord.Guild) -> tuple[int, int]:
        """
        For each text channel whose name matches a character name, find the single
        non-officer, non-bot member with access and link them to that Raider row.
        """
        officer_role_ids = settings.officer_role_id_set()
        linked = 0
        skipped = 0

        async with AsyncSessionLocal() as session:
            raiders: list[Raider] = list(
                await session.scalars(select(Raider).where(Raider.is_active == True))  # noqa: E712
            )
            # Clear all links first so removed/archived channels don't stay linked.
            # Skip locked entries (manually-linked officers).
            for r in raiders:
                if not r.discord_id_locked:
                    r.discord_id = None
            locked_discord_ids: set[str] = {
                r.discord_id for r in raiders if r.discord_id_locked and r.discord_id
            }
            name_to_raider: dict[str, Raider] = {
                _ascii_lower(r.character_name): r for r in raiders
            }

            for channel in guild.text_channels:
                if (
                    not channel.category
                    or channel.category.name != settings.discord_raider_category
                ):
                    continue
                raider = name_to_raider.get(_ascii_lower(channel.name))
                if raider is None:
                    continue

                # Use channel.overwrites rather than channel.members — overwrites are
                # always available regardless of whether the bot can see the channel,
                # and give us the explicit per-user grants without needing the cache.
                candidates = [
                    target
                    for target, overwrite in channel.overwrites.items()
                    if isinstance(target, discord.Member)
                    and not target.bot
                    and not any(r.id in officer_role_ids for r in target.roles)
                    and overwrite.view_channel is not False
                ]

                if len(candidates) != 1:
                    log.debug(
                        "Channel #%s: %d non-officer user overwrites, skipping",
                        channel.name,
                        len(candidates),
                    )
                    continue

                new_discord_id = str(candidates[0].id)
                if new_discord_id in locked_discord_ids:
                    log.debug(
                        "Channel #%s: discord_id %s is locked to another raider, skipping",
                        channel.name,
                        new_discord_id,
                    )
                    skipped += 1
                    continue
                if raider.discord_id != new_discord_id:
                    raider.discord_id = new_discord_id
                    linked += 1

            await session.commit()

        return linked, skipped

    @app_commands.command(
        name="link_raider",
        description="Manually link a Discord user to a raider (persists across /sync_roster)",
    )
    @app_commands.describe(
        member="Discord user to link", character_name="Exact character name"
    )
    @is_officer()
    async def link_raider(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        character_name: str,
    ) -> None:
        async with AsyncSessionLocal() as session:
            raider = await session.scalar(
                select(Raider).where(Raider.character_name.ilike(character_name))
            )
            if raider is None:
                await interaction.response.send_message(
                    f"No raider found matching '{character_name}'.", ephemeral=True
                )
                return
            raider.discord_id = str(member.id)
            raider.discord_id_locked = True
            await session.commit()

        await interaction.response.send_message(
            f"Linked **{raider.character_name}** to {member.mention} (locked — won't be cleared by /sync_roster).",
            ephemeral=True,
        )

    @app_commands.command(
        name="unlink_raider",
        description="Remove a manual Discord link from a raider",
    )
    @app_commands.describe(character_name="Exact character name")
    @is_officer()
    async def unlink_raider(
        self,
        interaction: discord.Interaction,
        character_name: str,
    ) -> None:
        async with AsyncSessionLocal() as session:
            raider = await session.scalar(
                select(Raider).where(Raider.character_name.ilike(character_name))
            )
            if raider is None:
                await interaction.response.send_message(
                    f"No raider found matching '{character_name}'.", ephemeral=True
                )
                return
            raider.discord_id = None
            raider.discord_id_locked = False
            await session.commit()

        await interaction.response.send_message(
            f"Unlinked **{raider.character_name}** and removed lock.", ephemeral=True
        )

    @app_commands.command(
        name="roster",
        description="Show the current active roster with Discord link status",
    )
    @is_officer()
    async def roster(self, interaction: discord.Interaction) -> None:
        async with AsyncSessionLocal() as session:
            raiders: list[Raider] = list(
                await session.scalars(
                    select(Raider)
                    .where(
                        Raider.is_active == True,  # noqa: E712
                        Raider.discord_id.is_not(None),
                    )
                    .order_by(Raider.bnet_rank, Raider.character_name)
                )
            )

        if not raiders:
            await interaction.response.send_message(
                "No linked raiders found.", ephemeral=True
            )
            return

        lines: list[str] = []
        for r in raiders:
            rank_label = (
                "Officer" if r.bnet_rank <= settings.bnet_officer_max_rank else "Raider"
            )
            lines.append(
                f"**{r.character_name}** ({r.wow_class}) — {rank_label} — <@{r.discord_id}>"
            )

        embed = discord.Embed(
            title=f"Renegades Roster — linked ({len(raiders)})",
            description="\n".join(lines),
            color=discord.Color.gold(),
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Roster(bot))
