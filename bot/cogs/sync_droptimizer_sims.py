"""Scheduled equivalent of /admin/'s "Run Droptimizer now" button (see
bot/raidbots_automation.py, scripts/run_raidbots_sims.py): runs the full all-raiders Droptimizer
batch automatically on the mornings after each raid night (Monday/Wednesday/Thursday, matching
bot/cogs/logs.py's RAID_DAYS) instead of relying on an officer remembering to click the button.
The manual button stays available for ad-hoc re-runs (e.g. right after a big gear night, or to
retry failures); this cog just adds an unattended default on top of it, sharing the same
one-run-at-a-time guard (bot/raidbots_run_control.py) so a scheduled run and a button-triggered
one can never race each other.

Every job still only actually resimulates a raider whose gear has changed since their last
successful sim of that job (shared.models.DroptimizerJobGearSnapshot, checked in
scripts/run_raidbots_sims.py), so a scheduled run on a quiet week mostly no-ops rather than
re-running the whole roster from scratch.

Scheduled for 5am UTC, a few hours after the 1am UTC nightly sync (bot/cogs/sync_kills.py)
finishes refreshing RaiderCurrentGear from Blizzard's armory, so it always runs against that
same night's freshly-synced gear.
"""

import datetime
import logging

from discord.ext import commands, tasks

from bot.raidbots_run_control import reserve_raidbots_run, spawn_raidbots_sim_subprocess
from shared.database import AsyncSessionLocal
from web.config import settings

log = logging.getLogger(__name__)

# Monday/Wednesday/Thursday, matching bot/cogs/logs.py's RAID_DAYS (the guild's raid schedule),
# so this runs the morning after each raid night.
SIM_DAYS = {0, 2, 3}


async def run_scheduled_sims() -> None:
    """Starts the full all-raiders Droptimizer batch, doing nothing if the automation kill
    switch is off or a run (scheduled or button-triggered) is already in progress.
    """
    if not settings.droptimizer_automation_enabled:
        return

    async with AsyncSessionLocal() as session:
        run = await reserve_raidbots_run(session)
        if run is None:
            log.info("Skipping scheduled Droptimizer run: one is already in progress.")
            return
        run_id = run.id

    log.info("Starting scheduled Droptimizer run %d...", run_id)
    await spawn_raidbots_sim_subprocess(run_id)


class SyncDroptimizerSims(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.sim_loop.start()

    def cog_unload(self) -> None:
        self.sim_loop.cancel()

    @tasks.loop(time=datetime.time(hour=5, minute=0, tzinfo=datetime.timezone.utc))
    async def sim_loop(self) -> None:
        if datetime.datetime.now(tz=datetime.timezone.utc).weekday() not in SIM_DAYS:
            return
        await run_scheduled_sims()

    @sim_loop.before_loop
    async def before_sim(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(SyncDroptimizerSims(bot))
