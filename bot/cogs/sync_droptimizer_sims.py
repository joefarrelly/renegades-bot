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

Scheduled for 5am UTC, an hour after the 4am UTC slot of the 2-hourly checks sync
(bot/cogs/sync_vault.py:run_checks_sync()) refreshes RaiderCurrentGear from Blizzard's armory,
so it always runs against freshly-synced gear.

Once the batch finishes, also pushes the roster's updated reports to wowaudit
(web/routers/admin.py:run_wowaudit_wishlist_upload, same as /admin/'s "Upload to wowaudit"
button), gated by its own AppSetting.wowaudit_auto_upload_enabled toggle independent of
AppSetting.sim_automation_enabled above: an officer can pause the automatic wowaudit push without
also pausing the sims themselves. See run_wowaudit_wishlist_upload's docstring for the
preserve-a-raider's-own-upload logic this goes through.
"""

import datetime
import logging

from discord.ext import commands, tasks

from bot.loop_guard import keep_loop_alive
from bot.raidbots_run_control import reserve_raidbots_run, spawn_raidbots_sim_subprocess
from shared.app_settings import get_app_settings
from shared.database import AsyncSessionLocal
from web.config import settings
from web.routers.admin import run_wowaudit_wishlist_upload

log = logging.getLogger(__name__)

# Monday/Wednesday/Thursday, matching bot/cogs/logs.py's RAID_DAYS (the guild's raid schedule),
# so this runs the morning after each raid night.
SIM_DAYS = {0, 2, 3}


async def run_scheduled_sims() -> None:
    """Starts the full all-raiders Droptimizer batch, doing nothing if the automation kill
    switch is off, AppSetting.sim_automation_enabled is off, or a run (scheduled or
    button-triggered) is already in progress. Pushes to wowaudit afterward, see module docstring.
    """
    if not settings.droptimizer_automation_enabled:
        return

    async with AsyncSessionLocal() as session:
        app_settings = await get_app_settings(session)
        if not app_settings.sim_automation_enabled:
            log.info("Skipping scheduled Droptimizer run: sim automation is paused.")
            return

        run = await reserve_raidbots_run(session)
        if run is None:
            log.info("Skipping scheduled Droptimizer run: one is already in progress.")
            return
        run_id = run.id

    log.info("Starting scheduled Droptimizer run %d...", run_id)
    await spawn_raidbots_sim_subprocess(run_id)

    async with AsyncSessionLocal() as session:
        app_settings = await get_app_settings(session)
        if not app_settings.wowaudit_auto_upload_enabled:
            return
        result = await run_wowaudit_wishlist_upload(session, trigger="scheduled")
        log.info("Post-sim wowaudit upload: %s", result)


class SyncDroptimizerSims(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.sim_loop.start()

    def cog_unload(self) -> None:
        self.sim_loop.cancel()

    @tasks.loop(time=datetime.time(hour=5, minute=0, tzinfo=datetime.timezone.utc))
    @keep_loop_alive("Scheduled Droptimizer run")
    async def sim_loop(self) -> None:
        if datetime.datetime.now(tz=datetime.timezone.utc).weekday() not in SIM_DAYS:
            return
        await run_scheduled_sims()

    @sim_loop.before_loop
    async def before_sim(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(SyncDroptimizerSims(bot))
