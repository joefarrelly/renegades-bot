#!/usr/bin/env python3
"""Runs a Raidbots Droptimizer sim for every active, Discord-linked raider (or, in one of the
modes below, every/one SimcDefaultProfile) via a headless browser (bot/raidbots_automation.py)
and ingests each finished report through the same path as a manually pasted report
(web/routers/raid.py:_ingest_droptimizer).

Every submission pastes an already-built SimC profile string into Raidbots' SimC Addon input
(bot/raidbots_automation.py:submit_paste_job) rather than looking a character up by name/realm --
for a real raider, this script builds that profile itself (_raider_simc_text) from
RaiderCurrentGear/Raider.race/Raider.level (all synced nightly, see bot/cogs/sync_kills.py) and
Raider.sim_spec, with no live Blizzard call needed. A raider with no sim_spec configured, or
whose sim_spec is a non-DPS spec (bot.raidbots_automation.NON_DPS_SPEC_NAMES), is skipped as a
benign result (_submit_raider_job) before a browser page is ever opened for them.

Usage (from inside the web container, or standalone -- no FastAPI request needed):
    python scripts/run_raidbots_sims.py <run_id> [mode] [target]

`run_id` is the id of a DroptimizerSimRun row already created by web/routers/admin.py's
run_raidbots_sims_now/run_raidbots_sims_test/run_raidbots_spec_sims_now/
run_raidbots_spec_sims_test with status="running" -- this script only updates that row as it
progresses, it doesn't create it (so the admin route can render a "started" state immediately on
redirect, before the subprocess has even launched a browser).

`mode`/`target` select one of six flows:
  - (omitted): the normal all-raiders flow -- every job type (bot/raidbots_automation.py:ALL_JOBS
    -- raid Mythic, raid Voidforged, both profession levels, and all 8 dungeons' vault/Voidforged
    variants) for every active, Discord-linked raider (non-DPS specs skipped per-raider, see
    above).
  - `raider <character_name>`: ALL_JOBS against just that one raider, for verifying new job types
    work before wiring them into the real all-raiders flow (see /admin/'s "Test a single raider"
    form).
  - `job <job_key>`: just one job (bot/raidbots_automation.py:ALL_JOBS, matched by
    DroptimizerJob.key) against every active/Discord-linked raider -- the same raider selection
    as the normal all-raiders flow, but without re-running every other job type for everyone
    (e.g. `job raid-sporefall-mythic` to backfill a newly added job for the whole roster without
    re-simming raid/M+/profession jobs that are already current).
  - `profile-season <season>`: ALL_JOBS for every SimcDefaultProfile in that season -- a
    spec-reference equivalent of the normal all-raiders flow, pasting each profile's raw_text
    into Raidbots instead of a real character's generated profile
    (bot/raidbots_automation.py:submit_paste_job).
  - `profile <filename>`: ALL_JOBS against just that one SimcDefaultProfile, the spec-reference
    equivalent of the `raider` test mode.
  - `retry <source_run_id>`: re-submits only the `(raider/profile, job)` pairs that failed
    (`results[].ok is False`) on a previous run, instead of re-running that run's every raider's
    full ALL_JOBS just to retry a handful of flaky jobs (see /admin/'s "Retry failed jobs"
    button). `raider` is looked up by character_name first, falling back to a SimcDefaultProfile
    matched by filename stem -- a failed result doesn't record which of the two it came from, but
    a real raider's character name and a profile's filename stem are never expected to collide.

Submits one raider/profile's jobs at a time: every job for the current subject is submitted
back-to-back with a randomized 5-15s stagger (so submissions don't look scripted), then the
script waits for all of that subject's reports to finish (or time out) before moving on to the
next subject -- deliberately serial across raiders/profiles, so the run looks like one person
working through Raidbots for one character before starting the next, rather than dozens of
raiders' jobs interleaved in flight at once.

Experimental and self-contained: see bot/raidbots_automation.py's module docstring for what to
delete to remove this feature.
"""

import asyncio
import itertools
import logging
import random
import sys
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple
from urllib.parse import parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from playwright.async_api import Page, async_playwright  # noqa: E402
from sqlalchemy import select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402
from sqlalchemy.orm import selectinload  # noqa: E402

from bot.raidbots_automation import (  # noqa: E402
    ALL_JOBS,
    NON_DPS_SPEC_NAMES,
    RUN_TIMEOUT_MS,
    DroptimizerJob,
    MissingSimSpecError,
    MissingTalentPresetError,
    NonDpsSpecError,
    NoDroptimizerCandidatesError,
    SimFailedError,
    is_report_ready,
    submit_paste_job,
)
from shared.database import AsyncSessionLocal  # noqa: E402
from shared.models import (  # noqa: E402
    DroptimizerConsumablePreset,
    DroptimizerSimRun,
    Raider,
    RaiderCurrentGear,
    SimcDefaultProfile,
    SimcTalentPreset,
)
from shared.simc_profile import build_simc_text  # noqa: E402
from web.config import settings  # noqa: E402
from web.routers.raid import _ingest_droptimizer  # noqa: E402

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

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
    """`job_key` is a DroptimizerJob.key distinguishing multiple jobs run against the same
    raider/profile. Kept as a separate field (not baked into a combined display string) so
    /admin/ can group results by raider itself.

    `benign=True` (NoDroptimizerCandidatesError -- Raidbots had no upgrade candidates to offer;
    NonDpsSpecError -- the raider's sim_spec isn't simmed by policy (healer, or Augmentation
    Evoker); MissingSimSpecError -- no sim_spec configured at all; or MissingTalentPresetError --
    no SimcTalentPreset for that class/spec -- none of these are an automation problem) counts
    toward `run.skipped` instead of `run.failed`, and is flagged in
    the stored result so /admin/'s Failure details/retry-failed flow can exclude it -- retrying a
    benign skip would just reproduce the same no-op every time.
    """
    log_label = f"{raider_name} ({job_key})" if job_key else raider_name
    async with AsyncSessionLocal() as session:
        run = await session.get(DroptimizerSimRun, run_id)
        run.completed += 1 if ok else 0
        if not ok:
            if benign:
                run.skipped += 1
            else:
                run.failed += 1
        run.results = [
            *run.results,
            {
                "raider": raider_name,
                "job": job_key,
                "ok": ok,
                "error": error,
                "benign": benign,
            },
        ]
        await session.commit()
    if not error:
        log.info("%s: sim ingested.", log_label)
    elif benign:
        # NoDroptimizerCandidatesError/NonDpsSpecError -- Raidbots genuinely had nothing to sim,
        # not a real problem, so this doesn't need the same attention as an actual failure.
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
    show which raiders and jobs are submitted-and-running rather than just a count that doesn't
    move while a whole batch is mid-flight.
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


async def _all_consumable_presets(
    session: AsyncSession,
) -> list[DroptimizerConsumablePreset]:
    """Eager-loads flask/food/potion (see bot/raidbots_automation.py:_apply_consumable_preset)
    since the DB session that fetches these closes before the Playwright automation loop below
    runs -- a lazy-loaded relationship accessed after that point would fail.
    """
    return list(
        await session.scalars(
            select(DroptimizerConsumablePreset).options(
                selectinload(DroptimizerConsumablePreset.flask),
                selectinload(DroptimizerConsumablePreset.food),
                selectinload(DroptimizerConsumablePreset.potion),
            )
        )
    )


async def _gear_by_raider(
    session: AsyncSession, raider_ids: list[int]
) -> dict[int, list[RaiderCurrentGear]]:
    """Loads every RaiderCurrentGear row for `raider_ids` up front, grouped by raider_id, so
    _raider_simc_text below never needs its own DB access -- same rationale as
    _all_consumable_presets (the session closes before the Playwright loop runs).
    """
    rows = list(
        await session.scalars(
            select(RaiderCurrentGear).where(RaiderCurrentGear.raider_id.in_(raider_ids))
        )
    )
    by_raider: dict[int, list[RaiderCurrentGear]] = {}
    for row in rows:
        by_raider.setdefault(row.raider_id, []).append(row)
    return by_raider


async def _talent_by_class_spec(session: AsyncSession) -> dict[tuple[str, str], str]:
    """(wow_class, spec) -> talent_string, for every configured SimcTalentPreset."""
    presets = list(await session.scalars(select(SimcTalentPreset)))
    return {(p.wow_class, p.spec): p.talent_string for p in presets}


def _raider_simc_text(
    raider: Raider, gear_rows: list[RaiderCurrentGear], talent_string: str | None
) -> str:
    """Builds a SimC profile for `raider` entirely from the DB (Raider.race/level +
    RaiderCurrentGear, both kept current by the nightly sync) -- no live Blizzard call needed at
    sim-submission time. `gear_rows` are already simc-slug keyed (RaiderCurrentGear.slot), so no
    slot translation is needed here unlike web/routers/simc_export.py's Blizzard-armory path.
    """
    profile = {
        "name": raider.character_name,
        "level": raider.level,
        "race_name": raider.race,
        "class_name": raider.wow_class,
    }
    items = [
        {
            "slot": row.slot,
            "item_id": row.item_id,
            "name": row.name,
            "bonus_ids": row.bonus_ids or [],
            "gem_ids": row.gem_ids or [],
            "enchant_id": row.enchant_id,
        }
        for row in gear_rows
    ]
    return build_simc_text(
        profile,
        items,
        raider.realm_slug,
        settings.bnet_region,
        raider.sim_spec,
        talent_string,
    )


class WorkItem(NamedTuple):
    """One (subject, job) submission -- `label` is a raider's character_name or a
    SimcDefaultProfile's filename stem, `job_key` distinguishes multiple jobs against the same
    subject. `submit` closes over whichever of Raider/SimcDefaultProfile this item is for, so the
    submission loop below doesn't need to know which kind it's driving.
    """

    label: str
    job_key: str | None
    submit: Callable[[Page], Awaitable[str]]


async def _submit_raider_job(
    page: Page,
    raider: Raider,
    job: DroptimizerJob,
    gear_rows: list[RaiderCurrentGear],
    talent_string: str | None,
    consumable_preset: DroptimizerConsumablePreset | None,
) -> str:
    """Validates `raider` has everything needed to build a SimC profile, then submits via
    submit_paste_job -- raises before ever opening a browser page for a raider we don't intend
    to (or can't) sim, so these show up as a benign skip in the run report exactly like a
    NoDroptimizerCandidatesError would, without wasting a real Playwright page load on them.
    """
    spec_name = raider.sim_spec
    if spec_name is None:
        raise MissingSimSpecError(
            f"{raider.character_name} has no Sim Spec set -- configure one in "
            "/raid/'s Roster tab."
        )
    if f"{spec_name} {raider.wow_class}" in NON_DPS_SPEC_NAMES:
        raise NonDpsSpecError(
            f"{raider.character_name} is {spec_name} {raider.wow_class} -- personal dps isn't "
            "a meaningful BIS signal for this spec, not simmed."
        )
    if raider.race is None or raider.level is None or not gear_rows:
        raise SimFailedError(
            f"{raider.character_name} has no synced gear/profile data yet -- wait for the "
            "nightly sync or use Refresh Gear on /raid/'s BIS tab."
        )
    if talent_string is None:
        raise MissingTalentPresetError(
            f"No SimcTalentPreset configured for {spec_name} {raider.wow_class} -- add one in "
            "/settings/'s Loot tab before simming this spec."
        )
    raw_text = _raider_simc_text(raider, gear_rows, talent_string)
    return await submit_paste_job(
        page, raider.character_name, raw_text, job, consumable_preset
    )


def _raider_work_items(
    raiders: list[Raider],
    jobs: list[DroptimizerJob],
    consumable_presets: list[DroptimizerConsumablePreset],
    gear_by_raider: dict[int, list[RaiderCurrentGear]],
    talent_by_class_spec: dict[tuple[str, str], str],
) -> list[WorkItem]:
    preset_by_class_spec = {(p.wow_class, p.spec): p for p in consumable_presets}
    return [
        WorkItem(
            raider.character_name,
            job.key,
            lambda page, r=raider, j=job: _submit_raider_job(
                page,
                r,
                j,
                gear_by_raider.get(r.id, []),
                talent_by_class_spec.get((r.wow_class, r.sim_spec)),
                preset_by_class_spec.get((r.wow_class, r.sim_spec)),
            ),
        )
        for raider in raiders
        for job in jobs
    ]


def _profile_work_items(
    profiles: list[SimcDefaultProfile], jobs: list[DroptimizerJob]
) -> list[WorkItem]:
    return [
        WorkItem(
            profile.filename.removesuffix(".simc"),
            job.key,
            lambda page, p=profile, j=job: submit_paste_job(
                page, p.filename, p.raw_text, j
            ),
        )
        for profile in profiles
        for job in jobs
    ]


async def _retry_work_items(
    session: AsyncSession, source_run_id: int
) -> list[WorkItem]:
    """Rebuilds WorkItems for just the failed `(raider/profile, job)` pairs from a previous run
    (DroptimizerSimRun.results, source_run_id) -- see this module's docstring for why `raider` is
    looked up as a real Raider first, falling back to a SimcDefaultProfile by filename stem.
    Excludes `benign=True` entries (see DroptimizerSimRun's docstring) -- Raidbots genuinely had
    no upgrade candidates for that job, which retrying won't change.

    Sorted by label before returning so main()'s itertools.groupby (which requires same-label
    items to already be consecutive) groups correctly regardless of the original results order --
    unlike _raider_work_items/_profile_work_items, which are naturally grouped by construction,
    failures can in principle interleave across subjects if a future change ever processes more
    than one subject's jobs concurrently.
    """
    source_run = await session.get(DroptimizerSimRun, source_run_id)
    if source_run is None:
        log.error("Source run %s not found.", source_run_id)
        return []

    consumable_presets = await _all_consumable_presets(session)
    preset_by_class_spec = {(p.wow_class, p.spec): p for p in consumable_presets}
    talent_by_class_spec = await _talent_by_class_spec(session)
    job_by_key = {job.key: job for job in ALL_JOBS}
    work_items = []
    for entry in source_run.results:
        if entry["ok"] or entry.get("benign"):
            continue
        job = job_by_key.get(entry["job"])
        if job is None:
            log.warning(
                "Unknown job key %r for %s, skipping.", entry["job"], entry["raider"]
            )
            continue

        raider = await session.scalar(
            select(Raider).where(Raider.character_name == entry["raider"])
        )
        if raider is not None:
            gear_rows = (await _gear_by_raider(session, [raider.id])).get(raider.id, [])
            work_items.append(
                WorkItem(
                    raider.character_name,
                    job.key,
                    lambda page, r=raider, j=job, g=gear_rows: _submit_raider_job(
                        page,
                        r,
                        j,
                        g,
                        talent_by_class_spec.get((r.wow_class, r.sim_spec)),
                        preset_by_class_spec.get((r.wow_class, r.sim_spec)),
                    ),
                )
            )
            continue

        profile = await session.scalar(
            select(SimcDefaultProfile).where(
                SimcDefaultProfile.filename == f"{entry['raider']}.simc"
            )
        )
        if profile is not None:
            work_items.append(
                WorkItem(
                    profile.filename.removesuffix(".simc"),
                    job.key,
                    lambda page, p=profile, j=job: submit_paste_job(
                        page, p.filename, p.raw_text, j
                    ),
                )
            )
            continue

        log.warning(
            "Could not resolve identity %r for retry, skipping.", entry["raider"]
        )

    work_items.sort(key=lambda item: item.label)
    return work_items


async def _active_linked_raiders(session: AsyncSession) -> list[Raider]:
    """Every active, Discord-linked raider -- healers and Augmentation Evoker are still excluded
    from real DPS sims (questionablyepic.com/live already covers healer simming separately), but
    now per-raider via Raider.sim_spec once each raider's job actually runs
    (bot.raidbots_automation.NON_DPS_SPEC_NAMES, checked in _submit_raider_job) rather than the
    coarse Raider.role field here -- role is manually set and can go stale in exactly the way
    sim_spec doesn't (see Raider.sim_spec's own docstring). Shared by the normal all-raiders flow
    and the `job` mode (see module docstring), so both flows always agree on who counts as a real
    roster member to consider.
    """
    return list(
        await session.scalars(
            select(Raider).where(
                Raider.is_active.is_(True),
                Raider.discord_id.is_not(None),
            )
        )
    )


async def main(run_id: int, mode: str | None = None, target: str | None = None) -> None:
    async with AsyncSessionLocal() as session:
        run = await session.get(DroptimizerSimRun, run_id)
        if run is None:
            log.error("DroptimizerSimRun %s not found.", run_id)
            return

        consumable_presets = await _all_consumable_presets(session)
        talent_by_class_spec = await _talent_by_class_spec(session)

        if mode == "raider":
            raider = await session.scalar(
                select(Raider).where(Raider.character_name == target)
            )
            if raider is None:
                log.error("Test raider %r not found.", target)
                run.status = "failed"
                await session.commit()
                return
            gear_by_raider = await _gear_by_raider(session, [raider.id])
            work_items = _raider_work_items(
                [raider],
                ALL_JOBS,
                consumable_presets,
                gear_by_raider,
                talent_by_class_spec,
            )
        elif mode == "job":
            job_by_key = {job.key: job for job in ALL_JOBS}
            job = job_by_key.get(target)
            if job is None:
                log.error("Job key %r not found in ALL_JOBS.", target)
                run.status = "failed"
                await session.commit()
                return
            raiders = await _active_linked_raiders(session)
            gear_by_raider = await _gear_by_raider(session, [r.id for r in raiders])
            work_items = _raider_work_items(
                raiders, [job], consumable_presets, gear_by_raider, talent_by_class_spec
            )
        elif mode == "profile":
            profile = await session.scalar(
                select(SimcDefaultProfile).where(SimcDefaultProfile.filename == target)
            )
            if profile is None:
                log.error("Spec profile %r not found.", target)
                run.status = "failed"
                await session.commit()
                return
            work_items = _profile_work_items([profile], ALL_JOBS)
        elif mode == "profile-season":
            profiles = list(
                await session.scalars(
                    select(SimcDefaultProfile)
                    .where(SimcDefaultProfile.season == target)
                    .order_by(SimcDefaultProfile.label)
                )
            )
            if not profiles:
                log.error("No SimcDefaultProfiles found for season %r.", target)
                run.status = "failed"
                await session.commit()
                return
            work_items = _profile_work_items(profiles, ALL_JOBS)
        elif mode == "retry":
            source_run_id = int(target)
            work_items = await _retry_work_items(session, source_run_id)
            if not work_items:
                log.error("No retryable failures found for run %s.", source_run_id)
                run.status = "failed"
                await session.commit()
                return
        else:
            raiders = await _active_linked_raiders(session)
            gear_by_raider = await _gear_by_raider(session, [r.id for r in raiders])
            work_items = _raider_work_items(
                raiders,
                ALL_JOBS,
                consumable_presets,
                gear_by_raider,
                talent_by_class_spec,
            )

        run.total = len(work_items)
        await session.commit()

    run_status = "done"
    try:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            context = await browser.new_context(
                user_agent=BROWSER_USER_AGENT, viewport=BROWSER_VIEWPORT
            )
            page = await context.new_page()

            for label, group_iter in itertools.groupby(
                work_items, key=lambda item: item.label
            ):
                pending: list[dict] = []
                for item in group_iter:
                    display = (
                        f"{item.label} ({item.job_key})" if item.job_key else item.label
                    )
                    await _set_status(run_id, f"Submitting {display}")
                    try:
                        report_id = await item.submit(page)
                    except (
                        NoDroptimizerCandidatesError,
                        NonDpsSpecError,
                        MissingSimSpecError,
                        MissingTalentPresetError,
                    ) as exc:
                        await _record_result(
                            run_id,
                            item.label,
                            item.job_key,
                            False,
                            str(exc),
                            benign=True,
                        )
                    except SimFailedError as exc:
                        await _record_result(
                            run_id, item.label, item.job_key, False, str(exc)
                        )
                    except Exception as exc:  # noqa: BLE001 - one job's failure must not abort the run
                        await _record_result(
                            run_id,
                            item.label,
                            item.job_key,
                            False,
                            f"Unexpected error: {exc}",
                        )
                    else:
                        pending.append(
                            {
                                "raider_name": item.label,
                                "job_key": item.job_key,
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

                # Don't start the next raider/profile until every one of this subject's
                # jobs has finished (or timed out) -- keeps submissions from ever
                # overlapping across subjects.
                while pending:
                    await _set_status(run_id, f"{label}: {len(pending)} pending")
                    await asyncio.sleep(POLL_INTERVAL_SECONDS)
                    pending = await _resolve_ready(run_id, pending)
                    await _sync_pending(run_id, pending)

            await browser.close()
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
    arg_mode = sys.argv[2] if len(sys.argv) > 2 else None
    arg_target = sys.argv[3] if len(sys.argv) > 3 else None
    asyncio.run(main(int(sys.argv[1]), arg_mode, arg_target))
