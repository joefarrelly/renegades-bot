#!/usr/bin/env python3
"""Runs a Raidbots Droptimizer sim for every active, Discord-linked raider via a headless
browser (bot/raidbots_automation.py) and ingests each finished report through the same path as a
manually pasted report (web/routers/raid.py:_ingest_droptimizer).

Usage (from inside the web container, or standalone -- no FastAPI request needed):
    python scripts/run_raidbots_sims.py <run_id> [test_raider_name]

`run_id` is the id of a DroptimizerSimRun row already created by
web/routers/admin.py:run_raidbots_sims_now (or run_raidbots_sims_test) with status="running" --
this script only updates that row as it progresses, it doesn't create it (so the admin route can
render a "started" state immediately on redirect, before the subprocess has even launched a
browser).

With `test_raider_name` given, runs every job type (bot/raidbots_automation.py:ALL_JOBS -- raid
Mythic, raid Voidforged, both profession levels, and all 8 dungeons' vault/Voidforged variants)
against just that one raider, for verifying new job types work before wiring them into the real
all-raiders flow (see /admin/'s "Test a single raider" form). Without it, runs the normal
all-raiders flow: RAID_MYTHIC_JOB only, for every active/Discord-linked/non-healer raider.

Submits runs in capped batches (MAX_CONCURRENT_SUBMISSIONS) with a randomized 5-15s stagger
between each submission (rather than a fixed interval, so submissions don't look scripted),
instead of fully waiting out one raider's run before starting the next -- confirmed real (see
bot/raidbots_automation.py's module docstring) that Raidbots runs multiple non-premium
submissions in parallel rather than queuing them behind each other, so there's no reason to pay
each raider's several-minutes-long sim time serially. The cap is a courtesy limit on a free
community tool, set generously (50, comfortably above today's ~26-raider roster) to leave room
for adding Mythic+ sims alongside raid sims later without needing to revisit this number.

Experimental and self-contained: see bot/raidbots_automation.py's module docstring for what to
delete to remove this feature.
"""

import asyncio
import logging
import random
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from playwright.async_api import async_playwright  # noqa: E402
from sqlalchemy import select  # noqa: E402

from bot.raidbots_automation import (  # noqa: E402
    ALL_JOBS,
    RAID_MYTHIC_JOB,
    RUN_TIMEOUT_MS,
    DroptimizerJob,
    NoDroptimizerCandidatesError,
    SimFailedError,
    is_report_ready,
    submit_job,
)
from shared.database import AsyncSessionLocal  # noqa: E402
from shared.models import DroptimizerSimRun, Raider  # noqa: E402
from web.routers.raid import _ingest_droptimizer  # noqa: E402

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

MAX_CONCURRENT_SUBMISSIONS = 50
SUBMIT_STAGGER_MIN_SECONDS = 5
SUBMIT_STAGGER_MAX_SECONDS = 15
POLL_INTERVAL_SECONDS = 60

# Playwright's bundled Chromium reports a "HeadlessChrome" user agent by default in some launch
# modes -- overridden here to a real desktop Chrome UA/viewport so requests don't self-identify
# as automated. Every other browser header (Accept, Accept-Language, sec-ch-ua, ...) is already
# sent normally, since this drives a real Chromium instance rather than raw HTTP requests.
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
BROWSER_VIEWPORT = {"width": 1366, "height": 900}


def _ingest_outcome(location: str) -> tuple[bool, str]:
    """_ingest_droptimizer redirects to a ?msg=...&type=success (or plain ?msg=...) query
    string rather than returning a value directly (it's shared with the officer-paste web
    route) -- this pulls the success flag and message back out of that redirect target.

    _err/_ok (web/routers/raid.py) build this as f"{url}?msg=...", where `url` is itself
    "/raid/#bis" -- confirmed real that this puts the query string *after* the URL fragment
    ("/raid/#bis?msg=...&type=success"), which urlparse treats as part of the fragment rather
    than the query, leaving urlparse(location).query empty. Splitting on the first "?" directly
    sidesteps that instead of relying on urlparse's query component.
    """
    if "?" not in location:
        return False, ""
    query = parse_qs(location.split("?", 1)[1])
    message = query.get("msg", [""])[0]
    success = query.get("type", [""])[0] == "success"
    return success, message


async def _record_result(
    run_id: int,
    raider_name: str,
    job_key: str | None,
    ok: bool,
    error: str | None,
    benign: bool = False,
) -> None:
    """`job_key` is None in the normal all-raiders flow (one job per raider, so the raider name
    alone identifies the entry); set to a DroptimizerJob.key in test-raider mode, where many jobs
    run against the same raider and need their own identity. Kept as a separate field (not
    baked into a combined display string) so /admin/ can group results by raider itself.
    """
    log_label = f"{raider_name} ({job_key})" if job_key else raider_name
    async with AsyncSessionLocal() as session:
        run = await session.get(DroptimizerSimRun, run_id)
        run.completed += 1 if ok else 0
        run.failed += 0 if ok else 1
        run.results = [
            *run.results,
            {"raider": raider_name, "job": job_key, "ok": ok, "error": error},
        ]
        await session.commit()
    if not error:
        log.info("%s: sim ingested.", log_label)
    elif benign:
        # NoDroptimizerCandidatesError -- Raidbots genuinely had nothing to sim, not a real
        # problem, so this doesn't need the same attention as an actual failure.
        log.info("%s: %s", log_label, error)
    else:
        log.warning("%s: %s", log_label, error)


async def _set_status(run_id: int, current_raider_name: str) -> None:
    async with AsyncSessionLocal() as session:
        run = await session.get(DroptimizerSimRun, run_id)
        run.current_raider_name = current_raider_name[:50]
        await session.commit()


async def _sync_pending(run_id: int, pending: list[dict]) -> None:
    """Writes the current in-memory pending list's raider/job identity to the DB, so /admin/ can
    show which raiders (and, in test mode, which jobs) are submitted-and-running rather than
    just a count that doesn't move while a whole batch is mid-flight.
    """
    async with AsyncSessionLocal() as session:
        run = await session.get(DroptimizerSimRun, run_id)
        run.pending = [
            {"raider": item["raider_name"], "job": item["job_key"]} for item in pending
        ]
        await session.commit()


async def _resolve_ready(run_id: int, pending: list[dict]) -> list[dict]:
    """Checks every pending report once; ingests any that finished, records a timeout failure
    for any that have been pending longer than RUN_TIMEOUT_MS, and returns whatever's left.
    """
    still_pending = []
    now = asyncio.get_running_loop().time()
    for item in pending:
        if now - item["submitted_at"] > RUN_TIMEOUT_MS / 1000:
            await _record_result(
                run_id,
                item["raider_name"],
                item["job_key"],
                False,
                f"Report never became available within {RUN_TIMEOUT_MS // 1000}s.",
            )
            continue

        if not await is_report_ready(item["report_id"]):
            still_pending.append(item)
            continue

        async with AsyncSessionLocal() as session:
            response = await _ingest_droptimizer(
                session,
                f"https://www.raidbots.com/simbot/report/{item['report_id']}",
            )
            ok, message = _ingest_outcome(response.headers["location"])
        await _record_result(
            run_id, item["raider_name"], item["job_key"], ok, None if ok else message
        )

    return still_pending


async def main(run_id: int, test_raider_name: str | None = None) -> None:
    async with AsyncSessionLocal() as session:
        run = await session.get(DroptimizerSimRun, run_id)
        if run is None:
            log.error("DroptimizerSimRun %s not found.", run_id)
            return

        if test_raider_name:
            raider = await session.scalar(
                select(Raider).where(Raider.character_name == test_raider_name)
            )
            if raider is None:
                log.error("Test raider %r not found.", test_raider_name)
                run.status = "failed"
                await session.commit()
                return
            work_items: list[tuple[Raider, DroptimizerJob]] = [
                (raider, job) for job in ALL_JOBS
            ]
        else:
            # Healers excluded -- a single-target Patchwerk DPS sim isn't a meaningful BIS check
            # for a healer's actual role.
            raiders = list(
                await session.scalars(
                    select(Raider).where(
                        Raider.is_active.is_(True),
                        Raider.discord_id.is_not(None),
                        Raider.role != "healer",
                    )
                )
            )
            work_items = [(raider, RAID_MYTHIC_JOB) for raider in raiders]

        run.total = len(work_items)
        await session.commit()

    pending: list[dict] = []
    run_status = "done"
    try:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            context = await browser.new_context(
                user_agent=BROWSER_USER_AGENT, viewport=BROWSER_VIEWPORT
            )
            page = await context.new_page()

            for raider, job in work_items:
                # In test mode (one raider, many jobs) the job key distinguishes each
                # submission; in the normal all-raiders flow (one job per raider) the raider's
                # own name is enough on its own, so job_key stays None.
                job_key = job.key if test_raider_name else None
                label = (
                    f"{raider.character_name} ({job_key})"
                    if job_key
                    else raider.character_name
                )
                while len(pending) >= MAX_CONCURRENT_SUBMISSIONS:
                    await _set_status(
                        run_id, f"{len(pending)} pending, waiting for a slot"
                    )
                    pending = await _resolve_ready(run_id, pending)
                    await _sync_pending(run_id, pending)
                    if len(pending) >= MAX_CONCURRENT_SUBMISSIONS:
                        await asyncio.sleep(POLL_INTERVAL_SECONDS)

                await _set_status(run_id, f"Submitting {label}")
                try:
                    report_id = await submit_job(page, raider, job)
                except NoDroptimizerCandidatesError as exc:
                    await _record_result(
                        run_id,
                        raider.character_name,
                        job_key,
                        False,
                        str(exc),
                        benign=True,
                    )
                except SimFailedError as exc:
                    await _record_result(
                        run_id, raider.character_name, job_key, False, str(exc)
                    )
                except Exception as exc:  # noqa: BLE001 - one job's failure must not abort the run
                    await _record_result(
                        run_id,
                        raider.character_name,
                        job_key,
                        False,
                        f"Unexpected error: {exc}",
                    )
                else:
                    pending.append(
                        {
                            "raider_name": raider.character_name,
                            "job_key": job_key,
                            "report_id": report_id,
                            "submitted_at": asyncio.get_running_loop().time(),
                        }
                    )
                    await _sync_pending(run_id, pending)
                await asyncio.sleep(
                    random.uniform(
                        SUBMIT_STAGGER_MIN_SECONDS, SUBMIT_STAGGER_MAX_SECONDS
                    )
                )

            await browser.close()

        while pending:
            await _set_status(run_id, f"{len(pending)} pending")
            await asyncio.sleep(POLL_INTERVAL_SECONDS)
            pending = await _resolve_ready(run_id, pending)
            await _sync_pending(run_id, pending)
    except Exception:
        log.exception("Raidbots sim run %s failed", run_id)
        run_status = "failed"
        raise
    finally:
        async with AsyncSessionLocal() as session:
            run = await session.get(DroptimizerSimRun, run_id)
            run.status = run_status
            run.current_raider_name = None
            run.pending = []
            run.finished_at = datetime.now(timezone.utc)
            await session.commit()

    print(
        f"Raidbots sim run {run_id} finished: {run.completed} succeeded, {run.failed} failed.",
        flush=True,
    )


if __name__ == "__main__":
    test_raider_name = sys.argv[2] if len(sys.argv) > 2 else None
    asyncio.run(main(int(sys.argv[1]), test_raider_name))
