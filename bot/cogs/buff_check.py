"""Officer command to check every player in the most recent pull picked up a required buff.

Manual for now (run after a pull finishes ingesting); may become an automatic check on the
first pull or two of a live report later on.
"""

import asyncio
import logging
from collections import defaultdict

import discord
import httpx
from discord import app_commands
from discord.ext import commands
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from bot.checks import is_officer
from bot.wcl_client import fetch_report_fights, fetch_report_table, get_token
from shared.database import AsyncSessionLocal
from shared.models import Fight, WarcraftLogsReport

log = logging.getLogger(__name__)

# Each entry is an independent requirement: a player must have at least one buff from "ids" at
# some point in the pull. A single-spell group (e.g. Vantus) just means "must have this exact
# buff". "label" is used to name the group in the Discord report.
REQUIRED_BUFF_GROUPS: list[dict] = [
    {"label": "Folio", "ids": [1287774, 1287771, 1287772, 1279613]},
    {"label": "Vantus", "ids": [1276682]},
]


async def _latest_fight(session) -> Fight | None:
    return await session.scalar(
        select(Fight)
        .join(WarcraftLogsReport)
        .options(selectinload(Fight.raw_events), selectinload(Fight.report))
        .order_by(WarcraftLogsReport.start_time.desc(), Fight.pull_number.desc())
        .limit(1)
    )


def _roster_from_player_details(player_details: dict | list) -> dict[int, str]:
    """actor id -> player name, from the fight's stored playerDetails.

    WCL returns an empty list (not the usual {tanks, healers, dps} dict) for zero-duration
    filler fights with no roster.
    """
    if isinstance(player_details, list):
        return {}
    return {
        player["id"]: player["name"]
        for role_players in player_details.values()
        for player in role_players
    }


class BuffCheck(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(
        name="check_buffs",
        description="Check every player in the most recent pull picked up a required buff",
    )
    @is_officer()
    async def check_buffs(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()

        async with AsyncSessionLocal() as session:
            fight = await _latest_fight(session)
            if fight is None:
                await interaction.followup.send(
                    "No ingested pulls found.", ephemeral=True
                )
                return
            roster = _roster_from_player_details(fight.raw_events.player_details)
            report_code = fight.report.report_code
            boss_name = fight.boss_name
            pull_number = fight.pull_number
            wcl_fight_id = fight.wcl_fight_id

        if not roster:
            await interaction.followup.send(
                f"No player roster found for {boss_name} pull {pull_number}.",
                ephemeral=True,
            )
            return

        token = await get_token()
        all_ids = [i for group in REQUIRED_BUFF_GROUPS for i in group["ids"]]
        async with httpx.AsyncClient(timeout=60) as client:
            report = await fetch_report_fights(client, token, report_code)
            wcl_fight = next(
                (f for f in report["fights"] if f["id"] == wcl_fight_id), None
            )
            if wcl_fight is None:
                await interaction.followup.send(
                    "Could not find this pull on Warcraft Logs.", ephemeral=True
                )
                return
            # `table` (not `events`) is queried scoped to just this pull: an aura's `bands`
            # reflect real uptime within the window even if it was applied before the pull
            # started, unlike `events`, which only returns an applybuff if one happened to fire
            # inside this exact window. Per-player breakdown requires one call per roster member
            # (targetID) -- omitting it collapses every buffed player into one combined timeline.
            # No filterExpression here -- confirmed against the live API that combining
            # filterExpression with targetID on this query silently returns zero auras even when
            # the aura is genuinely present, so the ability-id filter is applied client-side
            # below instead.
            tables = await asyncio.gather(
                *(
                    fetch_report_table(
                        client,
                        token,
                        report_code,
                        "Buffs",
                        [wcl_fight_id],
                        target_id=player_id,
                        hostility_type="Friendlies",
                    )
                    for player_id in roster
                )
            )

        wanted_ids = set(all_ids)
        buffed_by_ability: dict[int, set[int]] = defaultdict(set)
        for player_id, table in zip(roster, tables, strict=True):
            for aura in table.get("auras") or []:
                if aura["guid"] in wanted_ids and aura.get("bands"):
                    buffed_by_ability[aura["guid"]].add(player_id)

        missing_by_group: list[tuple[str, list[str]]] = []
        for group in REQUIRED_BUFF_GROUPS:
            group_buffed_ids: set[int] = set()
            for ability_id in group["ids"]:
                group_buffed_ids |= buffed_by_ability[ability_id]
            missing_ids = roster.keys() - group_buffed_ids
            if missing_ids:
                missing_by_group.append(
                    (
                        group["label"],
                        sorted(roster[actor_id] for actor_id in missing_ids),
                    )
                )

        if missing_by_group:
            lines = "\n".join(
                f"- {label}: {', '.join(names)}" for label, names in missing_by_group
            )
            msg = f"⚠️ **{boss_name}** pull {pull_number}: missing buffs\n{lines}"
        else:
            msg = f"✅ **{boss_name}** pull {pull_number}: all players had the buff."
        await interaction.followup.send(msg)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(BuffCheck(bot))
