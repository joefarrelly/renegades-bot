"""Spawns scripts/run_raidbots_sims.py as a background subprocess, shared by /admin/'s manual
Raidbots sim trigger routes (web/routers/admin.py) and the scheduled cog
(bot/cogs/sync_droptimizer_sims.py), which both need to run the exact same script the same way.

Kept separate from bot/raidbots_automation.py (which drives the Playwright browser itself and has
no DB access) since this module does touch the DB, creating the tracking DroptimizerSimRun row
that scripts/run_raidbots_sims.py then updates as it progresses.
"""

import asyncio
import logging
import sys
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.models import DroptimizerSimRun

log = logging.getLogger(__name__)


async def spawn_raidbots_sim_subprocess(
    run_id: int, mode: str | None = None, target: str | None = None
) -> None:
    """Runs scripts/run_raidbots_sims.py in a separate OS process, since a Playwright browser
    session driving one Raidbots sim after another can run for a long time (minutes per raider),
    so it must not tie up the caller's event loop. `mode`/`target`, if given, are passed straight
    through as the script's optional second/third argv (see that script's module docstring for
    the four (mode, target) combinations this drives).
    """
    args = [sys.executable, "scripts/run_raidbots_sims.py", str(run_id)]
    if mode:
        args += [mode, target or ""]
    process = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    if process.returncode != 0:
        log.error(
            "run_raidbots_sims.py exited %s: %s",
            process.returncode,
            stderr.decode(errors="replace").strip(),
        )
    elif stdout:
        log.info(stdout.decode(errors="replace").strip())


async def reserve_raidbots_run(session: AsyncSession) -> DroptimizerSimRun | None:
    """Refuses to reserve a run while one is already in progress, whether that other run was
    started by an officer clicking a button or by the scheduled cog, so two invocations of
    scripts/run_raidbots_sims.py can never race each other and double-submit the same raiders.
    Otherwise creates the tracking DroptimizerSimRun row and returns it. Deliberately doesn't
    spawn the subprocess itself: an HTTP caller wants to do that via FastAPI's BackgroundTasks,
    while the scheduled cog just fires it via asyncio.create_task, and this helper doesn't need
    to know which.
    """
    already_running = await session.scalar(
        select(DroptimizerSimRun).where(DroptimizerSimRun.status == "running").limit(1)
    )
    if already_running is not None:
        return None

    run = DroptimizerSimRun(
        status="running", started_at=datetime.now(timezone.utc), results=[]
    )
    session.add(run)
    await session.commit()
    return run
