"""Scheduled equivalent of /admin/'s "Run QE Live upgrade finder now" button (see
bot/qe_automation.py, scripts/run_qe_upgrade_finder.py): runs the full all-healers QE Live batch
automatically on the mornings after each raid night, same idiom as
bot/cogs/sync_droptimizer_sims.py. The manual button stays available for ad-hoc re-runs; this cog
just adds an unattended default on top of it, sharing its own one-run-at-a-time guard
(bot/qe_run_control.py, independent of the Droptimizer run guard) so a scheduled run and a
button-triggered one can never race each other.

Every raider still only actually re-runs through QE Live if their gear has changed since their
last successful result (shared.models.QeGearSnapshot, checked in
scripts/run_qe_upgrade_finder.py), so a scheduled run on a quiet week mostly no-ops.

Scheduled for 5:30am UTC, 30 minutes after the Droptimizer scheduled run (05:00 UTC) rather than
at the same instant: the VPS this runs on is memory-constrained (~3.7GiB RAM, relies on swap),
and two independent headless-Chromium automation runs starting simultaneously would compete for
that same limited headroom.

Once the batch finishes, also pushes the roster's updated reports to wowaudit
(web/routers/admin.py:run_wowaudit_wishlist_upload, same as /admin/'s "Upload to wowaudit"
button), gated by its own AppSetting.wowaudit_auto_upload_enabled toggle independent of
AppSetting.sim_automation_enabled above -- same idiom as bot/cogs/sync_droptimizer_sims.py's own
post-run upload, just for the healer side.
"""

import datetime
import logging

from discord.ext import commands, tasks

from bot.loop_guard import keep_loop_alive
from bot.qe_run_control import reserve_qe_run, spawn_qe_sim_subprocess
from shared.app_settings import get_app_settings
from shared.database import AsyncSessionLocal
from web.config import settings
from web.routers.admin import run_wowaudit_wishlist_upload

log = logging.getLogger(__name__)

# Monday/Wednesday/Thursday, matching bot/cogs/sync_droptimizer_sims.py's SIM_DAYS (the guild's
# raid schedule), so this runs the morning after each raid night.
SIM_DAYS = {0, 2, 3}


async def run_scheduled_qe_sims() -> None:
    """Starts the full all-healers QE Live batch, doing nothing if the automation kill switch is
    off, AppSetting.sim_automation_enabled is off, or a run (scheduled or button-triggered) is
    already in progress. Pushes to wowaudit afterward, see module docstring.
    """
    if not settings.qe_automation_enabled:
        return

    async with AsyncSessionLocal() as session:
        app_settings = await get_app_settings(session)
        if not app_settings.sim_automation_enabled:
            log.info("Skipping scheduled QE Live run: sim automation is paused.")
            return

        run = await reserve_qe_run(session)
        if run is None:
            log.info("Skipping scheduled QE Live run: one is already in progress.")
            return
        run_id = run.id

    log.info("Starting scheduled QE Live upgrade finder run %d...", run_id)
    await spawn_qe_sim_subprocess(run_id)

    async with AsyncSessionLocal() as session:
        app_settings = await get_app_settings(session)
        if not app_settings.wowaudit_auto_upload_enabled:
            return
        result = await run_wowaudit_wishlist_upload(session, trigger="scheduled")
        log.info("Post-sim wowaudit upload: %s", result)


class SyncQeUpgradeFinder(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.sim_loop.start()

    def cog_unload(self) -> None:
        self.sim_loop.cancel()

    @tasks.loop(time=datetime.time(hour=5, minute=30, tzinfo=datetime.timezone.utc))
    @keep_loop_alive("Scheduled QE Live run")
    async def sim_loop(self) -> None:
        if datetime.datetime.now(tz=datetime.timezone.utc).weekday() not in SIM_DAYS:
            return
        await run_scheduled_qe_sims()

    @sim_loop.before_loop
    async def before_sim(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(SyncQeUpgradeFinder(bot))
