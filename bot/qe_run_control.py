"""Spawns scripts/run_qe_upgrade_finder.py as a background subprocess, shared by /admin/'s manual
QE Live trigger routes (web/routers/admin.py) and the scheduled cog
(bot/cogs/sync_qe_upgrade_finder.py), which both need to run the exact same script the same way.

Kept separate from bot/qe_automation.py (which drives the Playwright browser itself and has no DB
access) since this module does touch the DB, creating the tracking QeUpgradeFinderRun row that
scripts/run_qe_upgrade_finder.py then updates as it progresses. Deliberately its own run/guard
rather than sharing bot/raidbots_run_control.py's: these are two independent automation
pipelines against two different third-party sites, so there's no reason a Raidbots run in
progress should block a QE Live run or vice versa.
"""

import asyncio
import logging
import sys
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.models import QeUpgradeFinderRun

log = logging.getLogger(__name__)


async def spawn_qe_sim_subprocess(
    run_id: int, mode: str | None = None, target: str | None = None
) -> None:
    """Runs scripts/run_qe_upgrade_finder.py in a separate OS process, since a Playwright browser
    session driving one healer after another can run for a while, so it must not tie up the
    caller's event loop. `mode`/`target`, if given, are passed straight through as the script's
    optional second/third argv (see that script's module docstring for the (mode, target)
    combinations this drives).
    """
    args = [sys.executable, "scripts/run_qe_upgrade_finder.py", str(run_id)]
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
            "run_qe_upgrade_finder.py exited %s: %s",
            process.returncode,
            stderr.decode(errors="replace").strip(),
        )
    elif stdout:
        log.info(stdout.decode(errors="replace").strip())


async def reserve_qe_run(session: AsyncSession) -> QeUpgradeFinderRun | None:
    """Refuses to reserve a run while one is already in progress, whether that other run was
    started by an officer clicking a button or by the scheduled cog, so two invocations of
    scripts/run_qe_upgrade_finder.py can never race each other and double-submit the same
    raiders. Otherwise creates the tracking QeUpgradeFinderRun row and returns it. Deliberately
    doesn't spawn the subprocess itself: same rationale as reserve_raidbots_run.
    """
    already_running = await session.scalar(
        select(QeUpgradeFinderRun)
        .where(QeUpgradeFinderRun.status == "running")
        .limit(1)
    )
    if already_running is not None:
        return None

    run = QeUpgradeFinderRun(
        status="running", started_at=datetime.now(timezone.utc), results=[]
    )
    session.add(run)
    await session.commit()
    return run


async def reap_orphaned_runs(session: AsyncSession) -> None:
    """Marks any QeUpgradeFinderRun still `status="running"` as failed. Called once at web
    process startup (see web/main.py's lifespan) -- same rationale as
    bot.raidbots_run_control.reap_orphaned_runs: spawn_qe_sim_subprocess's subprocess is a child
    of this process, so a restart always orphans an in-flight run's row.
    """
    stale_runs = await session.scalars(
        select(QeUpgradeFinderRun).where(QeUpgradeFinderRun.status == "running")
    )
    now = datetime.now(timezone.utc)
    reaped = 0
    for run in stale_runs:
        run.status = "failed"
        run.finished_at = now
        reaped += 1
    if reaped:
        await session.commit()
        log.warning("Reaped %d orphaned QE Live run(s) at startup", reaped)
