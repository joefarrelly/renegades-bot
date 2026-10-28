#!/usr/bin/env python3
"""Runs a Raidbots Droptimizer sim for every active, Discord-linked raider via a headless
browser (bot/raidbots_automation.py) and ingests each finished report through the same path as
a manually pasted report (web/routers/raid.py:_ingest_droptimizer).

Every submission pastes an already-built SimC profile string into Raidbots' SimC Addon input
(bot/raidbots_automation.py:submit_paste_job) rather than looking a character up by name/realm --
for a real raider, this script builds that profile itself (_raider_simc_text) from
RaiderCurrentGear/Raider.race/Raider.level and Raider.sim_spec. RaiderCurrentGear/race/level are
kept current by the 2-hourly checks sync (bot/cogs/sync_vault.py), but before a raider's job
batch runs this script also does its own live Blizzard armory re-fetch (_refresh_raider_gear)
right then, so a sim never runs against gear that's gone stale between the last 2-hourly sync
and whenever this run actually happens: a failed live refresh just falls back to the
last-synced data rather than aborting the raider's batch. A raider with no sim_spec configured,
whose sim_spec is a non-DPS spec (bot.raidbots_automation.NON_DPS_SPEC_NAMES), whose
gear/profile has never synced at all, or who has no SimcTalentPreset for their class/spec is
skipped (benign except for the gear case) before a browser page is ever opened for them
(_raider_precheck), checked once per raider (_partition_simmable_raiders), not once per job,
since every job for that raider would fail identically and there's no reason to pay the
per-submission stagger ~20 times over just to rediscover the same skip.

Usage (from inside the web container, or standalone: no FastAPI request needed):
    python scripts/run_raidbots_sims.py <run_id> [mode] [target]

`run_id` is the id of a DroptimizerSimRun row already created by web/routers/admin.py's
run_raidbots_sims_now/run_raidbots_sims_test: this script only updates that row as it
progresses, it doesn't create it (so the admin route can render a "started" state immediately on
redirect, before the subprocess has even launched a browser).

`mode`/`target` select one of four flows:
  - (omitted): the normal all-raiders flow: every job type (bot/raidbots_automation.py:ALL_JOBS
   : raid Mythic, raid Heroic, Epic Profession Items, and all 8 dungeons' +10 Vault) for every
    active, Discord-linked raider (non-DPS specs skipped per-raider, see above).
  - `raider <character_name>`: ALL_JOBS against just that one raider, for verifying new job types
    work before wiring them into the real all-raiders flow (see /admin/'s "Test a single raider"
    form).
  - `job <job_key>`: just one job (bot/raidbots_automation.py:ALL_JOBS, matched by
    DroptimizerJob.key) against every active/Discord-linked raider: the same raider selection
    as the normal all-raiders flow, but without re-running every other job type for everyone
    (e.g. `job raid-heroic` to backfill a newly added job for the whole roster without
    re-simming raid/M+/profession jobs that are already current).
  - `retry <source_run_id>`: re-submits only the `(raider, job)` pairs that failed
    (`results[].ok is False`) on a previous run, instead of re-running that run's every raider's
    full ALL_JOBS just to retry a handful of flaky jobs (see /admin/'s "Retry failed jobs"
    button). `raider` is looked up by character_name.

Submits one raider's jobs at a time: every job for the current raider is submitted back-to-back
with a randomized 5-15s stagger (so submissions don't look scripted), then the script waits for
all of that raider's reports to finish (or time out) before moving on to the next raider --
deliberately serial across raiders, so the run looks like one person working through Raidbots for
one character before starting the next, rather than dozens of raiders' jobs interleaved in
flight at once.

A fresh Chromium browser is launched per raider (closed before the next one starts), not one
launched once for the whole ~198-job run: confirmed live on prod (2026-08-17) that a single
long-lived browser instance accumulates orphaned renderer processes faster than the OS reaps
them, which exhausted a memory-constrained VPS's swap mid-run and stalled every subsequent
`page.goto` outright. Safe to recycle at the per-raider boundary since the pending-report wait
(`_resolve_ready`) is pure HTTP polling, not page-driven.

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

import httpx  # noqa: E402
from playwright.async_api import Page, async_playwright  # noqa: E402
from sqlalchemy import select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402
from sqlalchemy.orm import selectinload  # noqa: E402

from bot.blizzard import get_token  # noqa: E402
from bot.cogs.sync_kills import sync_raider_gear_and_profile  # noqa: E402
from bot.raidbots_automation import (  # noqa: E402
    ALL_JOBS,
    NON_DPS_SPEC_NAMES,
    PROFESSION_SOURCE_LABEL,
    RUN_TIMEOUT_MS,
    DroptimizerJob,
    GearUnchangedError,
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
    DroptimizerCraftedStatsPreset,
    DroptimizerJobGearSnapshot,
    DroptimizerSimRun,
    Raider,
    RaiderCurrentGear,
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
# modes: overridden here to a real desktop Chrome UA/viewport so requests don't self-identify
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
    route): this pulls the success flag and message back out of that redirect target.

    _err/_ok (web/routers/raid.py) build this as f"{url}?msg=...", where `url` is itself
    "/raid/#bis": confirmed real that this puts the query string *after* the URL fragment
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

    `benign=True` (NoDroptimizerCandidatesError: Raidbots had no upgrade candidates to offer;
    NonDpsSpecError: the raider's sim_spec is a healer spec, not simmed by policy;
    MissingSimSpecError: no sim_spec configured at all; or MissingTalentPresetError --
    no SimcTalentPreset for that class/spec: none of these are an automation problem) counts
    toward `run.skipped` instead of `run.failed`, and is flagged in
    the stored result so /admin/'s Failure details/retry-failed flow can exclude it: retrying a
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
        # NoDroptimizerCandidatesError/NonDpsSpecError: Raidbots genuinely had nothing to sim,
        # not a real problem, so this doesn't need the same attention as an actual failure.
        log.info("%s: %s", log_label, error)
    else:
        log.warning("%s: %s", log_label, error)


async def _record_gear_refresh(
    run_id: int, raider_name: str, ok: bool, error: str | None
) -> None:
    """Records whether _refresh_raider_gear's live Blizzard armory re-fetch succeeded for one
    raider, so /admin/ can show it alongside that raider's job outcomes: a failed refresh falls
    back to last-synced gear silently as far as the sim itself is concerned, but officers should
    still be able to see it happened. One entry per raider (not per job), same rationale as
    _raider_precheck being checked once per raider rather than once per job.
    """
    async with AsyncSessionLocal() as session:
        run = await session.get(DroptimizerSimRun, run_id)
        run.gear_refresh = [
            *run.gear_refresh,
            {"raider": raider_name, "ok": ok, "error": error},
        ]
        await session.commit()
    if ok:
        log.info("%s: gear refreshed from armory.", raider_name)
    else:
        log.warning("%s: gear refresh failed: %s", raider_name, error)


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

        try:
            async with AsyncSessionLocal() as session:
                response = await _ingest_droptimizer(
                    session,
                    f"https://www.raidbots.com/simbot/report/{item['report_id']}",
                )
                ok, message = _ingest_outcome(response.headers["location"])
        except Exception as exc:  # noqa: BLE001 - one job's failure must not abort the run
            ok, message = False, f"Unexpected error ingesting report: {exc}"
        await _record_result(
            run_id, item["raider_name"], item["job_key"], ok, None if ok else message
        )
        if ok:
            await _record_gear_snapshot(
                item["raider_id"], item["job_key"], item["gear_signature"]
            )

    return still_pending


async def _record_gear_snapshot(
    raider_id: int, job_key: str, gear_signature: list[dict]
) -> None:
    """Upserts the gear signature actually submitted for (raider_id, job_key) once its sim has
    been confirmed ingested, read back by _submit_raider_job on the next run to decide whether
    this exact job can be skipped (see DroptimizerJobGearSnapshot). Written only here, not at
    submission time, so a submission that times out or fails leaves the previous snapshot in
    place rather than recording gear that was never actually confirmed simmed.
    """
    async with AsyncSessionLocal() as session:
        existing = await session.scalar(
            select(DroptimizerJobGearSnapshot).where(
                DroptimizerJobGearSnapshot.raider_id == raider_id,
                DroptimizerJobGearSnapshot.job_key == job_key,
            )
        )
        now = datetime.now(timezone.utc)
        if existing is None:
            session.add(
                DroptimizerJobGearSnapshot(
                    raider_id=raider_id,
                    job_key=job_key,
                    gear_signature=gear_signature,
                    simmed_at=now,
                )
            )
        else:
            existing.gear_signature = gear_signature
            existing.simmed_at = now
        await session.commit()


async def _all_consumable_presets(
    session: AsyncSession,
) -> list[DroptimizerConsumablePreset]:
    """Eager-loads flask/food/potion (see bot/raidbots_automation.py:_apply_consumable_preset)
    since the DB session that fetches these closes before the Playwright automation loop below
    runs: a lazy-loaded relationship accessed after that point would fail.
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


async def _crafted_stats_by_class_spec(
    session: AsyncSession,
) -> dict[tuple[str, str], str]:
    """(wow_class, spec) -> preferred_stats, for every configured
    DroptimizerCraftedStatsPreset (see bot.raidbots_automation.PREFERRED_STATS_OPTIONS). For
    Raidbots automation, only ever consulted for PROFESSION_SOURCE_LABEL jobs; also reused as-is
    by scripts/run_qe_upgrade_finder.py to drive QE Live's own "Secondaries" dropdown (see
    bot.qe_automation._qe_secondaries_option_text). A raider whose (wow_class, sim_spec) has no
    preset here just leaves the site on its own default, unlike a missing talent preset.
    """
    presets = list(await session.scalars(select(DroptimizerCraftedStatsPreset)))
    return {(p.wow_class, p.spec): p.preferred_stats for p in presets}


async def _gear_by_raider(
    session: AsyncSession, raider_ids: list[int]
) -> dict[int, list[RaiderCurrentGear]]:
    """Loads every RaiderCurrentGear row for `raider_ids` up front, grouped by raider_id, so
    _raider_simc_text below never needs its own DB access: same rationale as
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


async def _gear_snapshots_by_raider(
    session: AsyncSession, raider_ids: list[int]
) -> dict[int, dict[str, list]]:
    """Loads every DroptimizerJobGearSnapshot for `raider_ids` up front, grouped by raider_id
    then job_key, same rationale as _gear_by_raider (the session closes before the Playwright
    loop runs, so _submit_raider_job can't look these up itself)."""
    rows = list(
        await session.scalars(
            select(DroptimizerJobGearSnapshot).where(
                DroptimizerJobGearSnapshot.raider_id.in_(raider_ids)
            )
        )
    )
    by_raider: dict[int, dict[str, list]] = {}
    for row in rows:
        by_raider.setdefault(row.raider_id, {})[row.job_key] = row.gear_signature
    return by_raider


async def _refresh_raider_gear(
    run_id: int,
    raider: Raider,
    gear_by_raider: dict[int, list[RaiderCurrentGear]],
    token: str,
) -> None:
    """Re-fetches `raider`'s currently-equipped gear and race/level from the Blizzard armory
    right before their job batch is submitted, rather than trusting whatever the last 2-hourly
    sync captured: gear can change between that sync and whenever this run happens, and
    an automated sim should reflect what's actually equipped right now, not a stale snapshot.
    Runs once per raider (not per job, same rationale as _raider_precheck), before
    _raider_precheck's gear/talent checks inside _submit_raider_job: so a raider only reaches
    the talent-preset check with fresh gear data.

    Mutates `raider` in place and updates `gear_by_raider[raider.id]` in place, both of which
    every already-built WorkItem closure for this raider reads lazily at submit time (see
    _raider_work_items/_retry_work_items), so no work item needs to be rebuilt after this runs.
    A failed refresh is logged, recorded via _record_gear_refresh, and swallowed rather than
    aborting this raider's batch: falls back to whatever gear was already loaded from the last
    2-hourly sync.
    """
    try:
        async with (
            httpx.AsyncClient(timeout=15) as client,
            AsyncSessionLocal() as session,
        ):
            fresh_raider = await session.get(Raider, raider.id)
            await sync_raider_gear_and_profile(client, token, session, fresh_raider)
            await session.commit()
            raider.race = fresh_raider.race
            raider.level = fresh_raider.level
            gear_by_raider[raider.id] = list(
                await session.scalars(
                    select(RaiderCurrentGear).where(
                        RaiderCurrentGear.raider_id == raider.id
                    )
                )
            )
    except httpx.HTTPError as exc:
        await _record_gear_refresh(run_id, raider.character_name, False, str(exc))
        return
    await _record_gear_refresh(run_id, raider.character_name, True, None)


async def _talent_by_class_spec(session: AsyncSession) -> dict[tuple[str, str], str]:
    """(wow_class, spec) -> talent_string, for every configured SimcTalentPreset."""
    presets = list(await session.scalars(select(SimcTalentPreset)))
    return {(p.wow_class, p.spec): p.talent_string for p in presets}


def _raider_simc_text(
    raider: Raider, gear_rows: list[RaiderCurrentGear], talent_string: str | None
) -> str:
    """Builds a SimC profile for `raider` entirely from the DB (Raider.race/level +
    RaiderCurrentGear, both kept current by the 2-hourly sync): no live Blizzard call needed at
    sim-submission time. `gear_rows` are already simc-slug keyed (RaiderCurrentGear.slot), so no
    slot translation is needed here.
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


def _gear_signature(gear_rows: list[RaiderCurrentGear]) -> list[dict]:
    """Sorted (by slot) list of {slot, item_id, bonus_ids, gem_ids, enchant_id}, a
    plain-equality-comparable snapshot of exactly what's equipped, used to detect whether a
    raider's gear has genuinely changed since their last successful sim of a given job (see
    DroptimizerJobGearSnapshot). Compared at this granularity (not just item_id) since a
    re-gem/re-enchant with no item swap can still move dps enough to be worth a fresh sim.
    """
    return sorted(
        (
            {
                "slot": row.slot,
                "item_id": row.item_id,
                "bonus_ids": row.bonus_ids or [],
                "gem_ids": row.gem_ids or [],
                "enchant_id": row.enchant_id,
            }
            for row in gear_rows
        ),
        key=lambda entry: entry["slot"],
    )


class WorkItem(NamedTuple):
    """One (raider, job) submission: `label` is the raider's character_name, `job_key`
    distinguishes multiple jobs against the same raider. `raider` is kept alongside `submit`
    (not just baked into its closure) so the main loop can run a live gear refresh once per
    raider group before dispatching that raider's jobs (see _refresh_raider_gear).
    """

    label: str
    job_key: str | None
    raider: Raider
    submit: Callable[[Page], Awaitable[str]]


def _raider_precheck(
    raider: Raider, gear_rows: list[RaiderCurrentGear], talent_string: str | None
) -> None:
    """Raises if `raider` can't be simmed at all: no Sim Spec set, a non-DPS spec by policy,
    no synced gear/profile data yet, or no SimcTalentPreset for their class/spec. Every one of
    these reasons is independent of which job is being submitted, so a raider who fails this
    check fails it identically for all ~20 jobs in ALL_JOBS. Callers check this once per
    raider (see _partition_simmable_raiders) rather than rediscovering the same failure job by
    job, each attempt paying the multi-second submission stagger for nothing.
    """
    spec_name = raider.sim_spec
    if spec_name is None:
        raise MissingSimSpecError(
            f"{raider.character_name} has no Sim Spec set: configure one in "
            "/raid/'s Roster tab."
        )
    if f"{spec_name} {raider.wow_class}" in NON_DPS_SPEC_NAMES:
        raise NonDpsSpecError(
            f"{raider.character_name} is {spec_name} {raider.wow_class}: personal dps isn't "
            "a meaningful BIS signal for this spec, not simmed."
        )
    if raider.race is None or raider.level is None or not gear_rows:
        raise SimFailedError(
            f"{raider.character_name} has no synced gear/profile data yet: wait for the "
            "next gear sync or use Refresh Gear on /raid/'s BIS tab."
        )
    if talent_string is None:
        raise MissingTalentPresetError(
            f"No SimcTalentPreset configured for {spec_name} {raider.wow_class}: add one in "
            "/settings/'s Loot tab before simming this spec."
        )


def _partition_simmable_raiders(
    raiders: list[Raider],
    gear_by_raider: dict[int, list[RaiderCurrentGear]],
    talent_by_class_spec: dict[tuple[str, str], str],
) -> tuple[list[Raider], list[tuple[Raider, str, bool]]]:
    """Splits `raiders` into those that pass _raider_precheck and those that don't (raider,
    message, benign), so main() can record a skip for every job of an un-simmable raider up
    front, with no browser page and no submission stagger, instead of looping through that
    raider's whole job list only to raise the same error each time. `benign` mirrors the
    classification already used by main()'s per-job exception handling:
    MissingSimSpecError/NonDpsSpecError/MissingTalentPresetError are benign (an officer setting
    to fix, not an automation problem); a plain SimFailedError (gear not synced) is not.
    """
    simmable = []
    skipped = []
    for raider in raiders:
        gear_rows = gear_by_raider.get(raider.id, [])
        talent_string = talent_by_class_spec.get((raider.wow_class, raider.sim_spec))
        try:
            _raider_precheck(raider, gear_rows, talent_string)
        except (MissingSimSpecError, NonDpsSpecError, MissingTalentPresetError) as exc:
            skipped.append((raider, str(exc), True))
        except SimFailedError as exc:
            skipped.append((raider, str(exc), False))
        else:
            simmable.append(raider)
    return simmable, skipped


async def _submit_raider_job(
    page: Page,
    raider: Raider,
    job: DroptimizerJob,
    gear_rows: list[RaiderCurrentGear],
    talent_string: str | None,
    consumable_preset: DroptimizerConsumablePreset | None,
    existing_signature: list[dict] | None,
    preferred_stats: str | None = None,
) -> str:
    """Validates `raider` has everything needed to build a SimC profile, then submits via
    submit_paste_job: raises before ever opening a browser page for a raider we don't intend
    to (or can't) sim, so these show up as a benign skip in the run report exactly like a
    NoDroptimizerCandidatesError would, without wasting a real Playwright page load on them.

    `existing_signature` is this (raider, job)'s last confirmed-simmed gear signature
    (DroptimizerJobGearSnapshot), or None if this job has never been successfully simmed for this
    raider yet. If the raider's current gear matches it exactly, the existing sim is still valid
    and resubmitting would only reproduce it, so this raises GearUnchangedError instead:
    another benign skip, same treatment as NoDroptimizerCandidatesError.

    `preferred_stats` is a no-op for every job whose source isn't PROFESSION_SOURCE_LABEL (see
    bot.raidbots_automation._select_source_and_configure).
    """
    _raider_precheck(raider, gear_rows, talent_string)
    if (
        existing_signature is not None
        and _gear_signature(gear_rows) == existing_signature
    ):
        raise GearUnchangedError(
            f"{raider.character_name}'s gear hasn't changed since the last {job.key} sim, "
            "skipped."
        )
    raw_text = _raider_simc_text(raider, gear_rows, talent_string)
    return await submit_paste_job(
        page, raider.character_name, raw_text, job, consumable_preset, preferred_stats
    )


def _raider_work_items(
    raiders: list[Raider],
    jobs: list[DroptimizerJob],
    consumable_presets: list[DroptimizerConsumablePreset],
    gear_by_raider: dict[int, list[RaiderCurrentGear]],
    talent_by_class_spec: dict[tuple[str, str], str],
    gear_snapshots_by_raider: dict[int, dict[str, list]],
    crafted_stats_by_class_spec: dict[tuple[str, str], str],
) -> list[WorkItem]:
    preset_by_class_spec = {(p.wow_class, p.spec): p for p in consumable_presets}
    return [
        WorkItem(
            raider.character_name,
            job.key,
            raider,
            lambda page, r=raider, j=job: _submit_raider_job(
                page,
                r,
                j,
                gear_by_raider.get(r.id, []),
                talent_by_class_spec.get((r.wow_class, r.sim_spec)),
                preset_by_class_spec.get((r.wow_class, r.sim_spec)),
                gear_snapshots_by_raider.get(r.id, {}).get(j.key),
                crafted_stats_by_class_spec.get((r.wow_class, r.sim_spec))
                if j.source_label == PROFESSION_SOURCE_LABEL
                else None,
            ),
        )
        for raider in raiders
        for job in jobs
    ]


async def _retry_work_items(
    session: AsyncSession, source_run_id: int
) -> tuple[list[WorkItem], dict[int, list[RaiderCurrentGear]]]:
    """Rebuilds WorkItems for just the failed `(raider, job)` pairs from a previous run
    (DroptimizerSimRun.results, source_run_id). Excludes `benign=True` entries (see
    DroptimizerSimRun's docstring): Raidbots genuinely had no upgrade candidates for that job,
    which retrying won't change.

    Also returns a shared gear_by_raider dict (mirroring _raider_work_items, rather than baking
    a fixed gear snapshot into each closure) so main()'s per-raider live gear refresh
    (_refresh_raider_gear) works the same way for a retry run as for every other mode.

    Sorted by label before returning so main()'s itertools.groupby (which requires same-label
    items to already be consecutive) groups correctly regardless of the original results order --
    unlike _raider_work_items, which is naturally grouped by construction, failures can in
    principle interleave across raiders if a future change ever processes more than one raider's
    jobs concurrently.
    """
    source_run = await session.get(DroptimizerSimRun, source_run_id)
    if source_run is None:
        log.error("Source run %s not found.", source_run_id)
        return [], {}

    consumable_presets = await _all_consumable_presets(session)
    preset_by_class_spec = {(p.wow_class, p.spec): p for p in consumable_presets}
    talent_by_class_spec = await _talent_by_class_spec(session)
    crafted_stats_by_class_spec = await _crafted_stats_by_class_spec(session)
    job_by_key = {job.key: job for job in ALL_JOBS}

    entries: list[tuple[Raider, DroptimizerJob]] = []
    raider_ids: set[int] = set()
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
        if raider is None:
            log.warning(
                "Could not resolve raider %r for retry, skipping.", entry["raider"]
            )
            continue
        entries.append((raider, job))
        raider_ids.add(raider.id)

    gear_by_raider = await _gear_by_raider(session, list(raider_ids))
    gear_snapshots_by_raider = await _gear_snapshots_by_raider(
        session, list(raider_ids)
    )
    work_items = [
        WorkItem(
            raider.character_name,
            job.key,
            raider,
            lambda page, r=raider, j=job: _submit_raider_job(
                page,
                r,
                j,
                gear_by_raider.get(r.id, []),
                talent_by_class_spec.get((r.wow_class, r.sim_spec)),
                preset_by_class_spec.get((r.wow_class, r.sim_spec)),
                gear_snapshots_by_raider.get(r.id, {}).get(j.key),
                crafted_stats_by_class_spec.get((r.wow_class, r.sim_spec))
                if j.source_label == PROFESSION_SOURCE_LABEL
                else None,
            ),
        )
        for raider, job in entries
    ]
    work_items.sort(key=lambda item: item.label)
    return work_items, gear_by_raider


async def _active_linked_raiders(session: AsyncSession) -> list[Raider]:
    """Every active, Discord-linked raider, regardless of spec: the neutral base roster query
    shared by both this script's DPS flow (via _active_dps_raiders below) and
    scripts/run_qe_upgrade_finder.py's healer flow (which imports this function directly and
    applies its own healer filter), so both always agree on who counts as a real roster member to
    consider before either applies its own spec-eligibility filter.
    """
    return list(
        await session.scalars(
            select(Raider).where(
                Raider.is_active.is_(True),
                Raider.discord_id.is_not(None),
            )
        )
    )


def _is_dps_raider(raider: Raider) -> bool:
    """True if `raider.sim_spec` is set and isn't one of NON_DPS_SPEC_NAMES's 7 healer specs --
    questionablyepic.com/live's own automation (scripts/run_qe_upgrade_finder.py) covers healer
    simming separately, so a healer spec isn't a meaningful Droptimizer candidate. Augmentation
    Evoker is NOT excluded here despite its near-zero personal damage (see
    bot.raidbots_automation.NON_DPS_SPEC_NAMES's docstring): unlike a healer spec it has nowhere
    else to go (QE Live doesn't cover it either), so it's still simmed via Raidbots rather than
    disappearing from gearing coverage entirely. A raider with no sim_spec set can't be classified
    either way, so is excluded here too.
    """
    return (
        raider.sim_spec is not None
        and f"{raider.sim_spec} {raider.wow_class}" not in NON_DPS_SPEC_NAMES
    )


async def _active_dps_raiders(session: AsyncSession) -> list[Raider]:
    """_active_linked_raiders filtered to real Droptimizer candidates (see _is_dps_raider) --
    used by the default all-raiders flow and the `job` mode, so a healer/no-sim-spec raider is
    excluded from the roster up front rather than being included and then generating a skip
    result for every one of ALL_JOBS's ~20 jobs (previously the case: _raider_precheck already
    rejected them per-job, but that meant every healer raider still cluttered /admin/'s run
    summary with ~20 "skipped" rows apiece). Not used by "raider" mode (an explicit single-raider
    test should still surface a clear NonDpsSpecError/MissingSimSpecError if the chosen raider
    turns out not to be DPS-eligible, rather than silently no-op) or "retry" mode (already scoped
    to specific previously-attempted raiders).
    """
    return [r for r in await _active_linked_raiders(session) if _is_dps_raider(r)]


async def main(run_id: int, mode: str | None = None, target: str | None = None) -> None:
    # Populated for every mode except "retry" (which only ever re-submits specific already-known
    # (raider, job) failures, never a raider's whole job batch); see _partition_simmable_raiders.
    skipped_raiders: list[tuple[Raider, str, bool]] = []
    jobs_for_mode: list[DroptimizerJob] = []

    async with AsyncSessionLocal() as session:
        run = await session.get(DroptimizerSimRun, run_id)
        if run is None:
            log.error("DroptimizerSimRun %s not found.", run_id)
            return

        consumable_presets = await _all_consumable_presets(session)
        talent_by_class_spec = await _talent_by_class_spec(session)
        crafted_stats_by_class_spec = await _crafted_stats_by_class_spec(session)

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
            gear_snapshots_by_raider = await _gear_snapshots_by_raider(
                session, [raider.id]
            )
            jobs_for_mode = ALL_JOBS
            simmable, skipped_raiders = _partition_simmable_raiders(
                [raider], gear_by_raider, talent_by_class_spec
            )
            work_items = _raider_work_items(
                simmable,
                jobs_for_mode,
                consumable_presets,
                gear_by_raider,
                talent_by_class_spec,
                gear_snapshots_by_raider,
                crafted_stats_by_class_spec,
            )
            run.total = len(jobs_for_mode)
        elif mode == "job":
            job_by_key = {job.key: job for job in ALL_JOBS}
            job = job_by_key.get(target)
            if job is None:
                log.error("Job key %r not found in ALL_JOBS.", target)
                run.status = "failed"
                await session.commit()
                return
            raiders = await _active_dps_raiders(session)
            gear_by_raider = await _gear_by_raider(session, [r.id for r in raiders])
            gear_snapshots_by_raider = await _gear_snapshots_by_raider(
                session, [r.id for r in raiders]
            )
            jobs_for_mode = [job]
            simmable, skipped_raiders = _partition_simmable_raiders(
                raiders, gear_by_raider, talent_by_class_spec
            )
            work_items = _raider_work_items(
                simmable,
                jobs_for_mode,
                consumable_presets,
                gear_by_raider,
                talent_by_class_spec,
                gear_snapshots_by_raider,
                crafted_stats_by_class_spec,
            )
            run.total = len(raiders)
        elif mode == "retry":
            source_run_id = int(target)
            work_items, gear_by_raider = await _retry_work_items(session, source_run_id)
            if not work_items:
                log.error("No retryable failures found for run %s.", source_run_id)
                run.status = "failed"
                await session.commit()
                return
            run.total = len(work_items)
        else:
            raiders = await _active_dps_raiders(session)
            gear_by_raider = await _gear_by_raider(session, [r.id for r in raiders])
            gear_snapshots_by_raider = await _gear_snapshots_by_raider(
                session, [r.id for r in raiders]
            )
            jobs_for_mode = ALL_JOBS
            simmable, skipped_raiders = _partition_simmable_raiders(
                raiders, gear_by_raider, talent_by_class_spec
            )
            work_items = _raider_work_items(
                simmable,
                jobs_for_mode,
                consumable_presets,
                gear_by_raider,
                talent_by_class_spec,
                gear_snapshots_by_raider,
                crafted_stats_by_class_spec,
            )
            run.total = len(raiders) * len(jobs_for_mode)

        await session.commit()

    # Recorded up front, synchronously, before the browser even launches: every job for one of
    # these raiders would fail identically (see _raider_precheck), so there's nothing to gain by
    # opening a page and waiting out the submission stagger ~20 times just to rediscover that.
    for skipped_raider, message, benign in skipped_raiders:
        for skipped_job in jobs_for_mode:
            await _record_result(
                run_id,
                skipped_raider.character_name,
                skipped_job.key,
                False,
                message,
                benign=benign,
            )

    try:
        gear_refresh_token = await get_token()
    except httpx.HTTPError as exc:
        log.warning(
            "Could not get a Blizzard token for live gear refresh: sims will use "
            "last-synced gear instead: %s",
            exc,
        )
        gear_refresh_token = None

    run_status = "done"
    try:
        async with async_playwright() as playwright:
            for label, group_iter in itertools.groupby(
                work_items, key=lambda item: item.label
            ):
                group_items = list(group_iter)
                # Fresh browser per raider -- see module docstring for why.
                browser = await playwright.chromium.launch()
                try:
                    context = await browser.new_context(
                        user_agent=BROWSER_USER_AGENT, viewport=BROWSER_VIEWPORT
                    )
                    page = await context.new_page()

                    if gear_refresh_token is not None:
                        await _refresh_raider_gear(
                            run_id,
                            group_items[0].raider,
                            gear_by_raider,
                            gear_refresh_token,
                        )
                    pending: list[dict] = []
                    for item in group_items:
                        display = (
                            f"{item.label} ({item.job_key})"
                            if item.job_key
                            else item.label
                        )
                        await _set_status(run_id, f"Submitting {display}")
                        try:
                            report_id = await item.submit(page)
                        except (
                            NoDroptimizerCandidatesError,
                            NonDpsSpecError,
                            MissingSimSpecError,
                            MissingTalentPresetError,
                            GearUnchangedError,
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
                                    "raider_id": item.raider.id,
                                    "job_key": item.job_key,
                                    "report_id": report_id,
                                    "submitted_at": asyncio.get_running_loop().time(),
                                    "gear_signature": _gear_signature(
                                        gear_by_raider.get(item.raider.id, [])
                                    ),
                                }
                            )
                            await _sync_pending(run_id, pending)
                        await asyncio.sleep(
                            random.uniform(
                                SUBMIT_STAGGER_MIN_SECONDS, SUBMIT_STAGGER_MAX_SECONDS
                            )
                        )

                    # Don't start the next raider/profile until every one of this subject's
                    # jobs has finished (or timed out): keeps submissions from ever
                    # overlapping across subjects. Purely HTTP-polling (_resolve_ready), not
                    # page-driven, so it's safe to run with the browser about to close below.
                    while pending:
                        await _set_status(run_id, f"{label}: {len(pending)} pending")
                        await asyncio.sleep(POLL_INTERVAL_SECONDS)
                        pending = await _resolve_ready(run_id, pending)
                        await _sync_pending(run_id, pending)
                finally:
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
