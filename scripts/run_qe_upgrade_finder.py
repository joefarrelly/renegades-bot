#!/usr/bin/env python3
"""Runs questionablyepic.com/live's ("QE Live") healer Upgrade Finder for every active,
Discord-linked healer raider via a headless browser (bot/qe_automation.py) and ingests each
result into shared.models.QeUpgradeFinderSim.

The healer equivalent of scripts/run_raidbots_sims.py, substantially simpler than Raidbots'
~20-job matrix: each raider only ever needs bot.qe_automation.RAID_DIFFICULTIES' 2 runs
("Mythic" then "Heroic", QE Live's own Raid Difficulty picker being confirmed single-select, see
bot/qe_automation.py:_select_raid_difficulty), not one job per source/dungeon/level combination
-- a single "Upgrade Finder" run already covers Dungeon/Crafted/Delves upgrades together
regardless of which raid difficulty is selected, so only the raid-specific candidates actually
differ between the 2 runs (see web/routers/raid.py:_upsert_qe_sim for how both runs' raid items
end up coexisting in one stored row). No talent system either (so no SimcTalentPreset lookup),
and no queued/multi-minute sim step (QE's "GO!" computes and uploads its result synchronously,
captured directly rather than submitted-then-polled). It does reuse Raidbots automation's
DroptimizerCraftedStatsPreset (_crafted_stats_by_class_spec) to override QE Live's own
"Secondaries" crafted-stat dropdown, same as Raidbots' "Preferred Stats" (see
bot/qe_automation.py's module docstring).

Each of those 2 runs is itself now 2 passes, not 1: QE Live's own "% Upgrade" value (the default,
matching what this script always captured before) alongside a raw HPS number, giving healers the
same "absolute value gained, not just a percent" data DPS raiders already get from Droptimizer's
`dps_gain` (see shared/models.py:DroptimizerSim's docstring). The 2nd pass reconfigures the same
raid_difficulty with Optional Settings' "Upgrade Finder" dropdown switched to "Show HPS" (see
bot/qe_automation.py:UPGRADE_FINDER_DISPLAY_MODES/configure_upgrade_finder) and merges its
candidates into the 1st pass's by item_id, confirmed live to always be the same candidate set
just with a different displayed value -- so this doubles this script's own page-navigation count
per raider (4 "Go!" clicks total per raider now, not 2), which is also why the browser is now
recycled per raider (see below) rather than once for the whole run.

Every submission pastes an already-built SimC profile string into QE Live's Import Gear form,
built the same way Raidbots automation builds one: _raider_simc_text/_gear_signature are
imported straight from scripts/run_raidbots_sims.py rather than duplicated, since the logic is
identical (RaiderCurrentGear/Raider.race/Raider.level via shared/simc_profile.py); this script
always calls it with talent_string=None since QE Live doesn't use talents. Like Raidbots
automation, this script also does its own live Blizzard armory re-fetch right before each
raider's run (_refresh_raider_gear, mirrors scripts/run_raidbots_sims.py's own version but
writes to QeUpgradeFinderRun.gear_refresh instead of DroptimizerSimRun's), so a submission never
runs against gear that's gone stale since the last nightly sync (bot/cogs/sync_kills.py): a
failed live refresh just falls back to the last-synced data rather than aborting the raider's
run.

Usage (from inside the bot/web container, or standalone: no FastAPI request needed):
    python scripts/run_qe_upgrade_finder.py <run_id> [mode] [target]

`run_id` is the id of a QeUpgradeFinderRun row already created by web/routers/admin.py's
run_qe_upgrade_finder_now/run_qe_upgrade_finder_test: this script only updates that row as it
progresses, it doesn't create it (same rationale as run_raidbots_sims.py).

`mode`/`target` select one of three flows:
  - (omitted): the normal all-healers flow: every active, Discord-linked raider whose
    (wow_class, sim_spec) is one of QE Live's 7 supported healer specs (see
    bot.qe_automation.HEALER_SPEC_TILES); every other raider is skipped as a benign
    QeNonHealerSpecError.
  - `raider <character_name>`: just that one raider, for verifying the automation against a
    single healer before trusting a full run (see /admin/'s "Test a single raider" form).
  - `retry <source_run_id>`: re-runs only the raiders that failed non-benignly on a previous run.

Unlike Raidbots automation (one browser page reused across ~20 jobs for the same raider), each
raider here gets a fresh browser (not just a fresh `browser.new_context()` off one shared
Chromium instance, as an earlier version of this script did): confirmed live on prod (2026-08-17,
see scripts/run_raidbots_sims.py's own module docstring) that a single long-lived Chromium
instance accumulates orphaned renderer processes over a long run faster than the OS reaps them,
which is enough to exhaust a memory-constrained VPS's swap outright -- a real risk this script now
shares, having doubled its own per-raider page-navigation count (see the "Show HPS" 2nd pass
above). Safe to recycle at the per-raider boundary for the same reason as Raidbots automation: no
QE Live submission is ever left in flight across that boundary. Submissions across raiders are
still staggered with a random delay, same as Raidbots automation, so a scheduled run doesn't look
scripted.

Experimental and self-contained: see bot/qe_automation.py's module docstring for what to delete
to remove this feature.
"""

import asyncio
import logging
import random
import sys
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402
from playwright.async_api import async_playwright  # noqa: E402
from sqlalchemy import select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from bot.blizzard import get_token  # noqa: E402
from bot.cogs.sync_kills import sync_raider_gear_and_profile  # noqa: E402
from bot.qe_automation import (  # noqa: E402
    HEALER_SPEC_TILES,
    RAID_DIFFICULTIES,
    QeGearUnchangedError,
    QeMissingSimSpecError,
    QeNonHealerSpecError,
    QeSimFailedError,
    annotate_tier,
    configure_upgrade_finder,
    import_gear,
    onboard_if_needed,
    scrape_upgrades_by_slot,
    submit_and_capture_result,
)
from scripts.run_raidbots_sims import (  # noqa: E402
    BROWSER_USER_AGENT,
    BROWSER_VIEWPORT,
    SUBMIT_STAGGER_MAX_SECONDS,
    SUBMIT_STAGGER_MIN_SECONDS,
    _active_linked_raiders,
    _crafted_stats_by_class_spec,
    _gear_by_raider,
    _gear_signature,
    _raider_simc_text,
)
from shared.database import AsyncSessionLocal  # noqa: E402
from shared.models import (  # noqa: E402
    QeGearSnapshot,
    QeUpgradeFinderRun,
    Raider,
    RaiderCurrentGear,
)
from web.routers.raid import _upsert_qe_sim  # noqa: E402

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)


def _raider_precheck(raider: Raider, gear_rows: list[RaiderCurrentGear]) -> None:
    """Raises if `raider` can't be run through QE Live at all: no Sim Spec set, a spec QE Live
    doesn't support (anything but the 7 healer specs), or no synced gear/profile data yet. Every
    reason is checked once per raider (see _partition_healers), same rationale as Raidbots
    automation's _raider_precheck.
    """
    spec_name = raider.sim_spec
    if spec_name is None:
        raise QeMissingSimSpecError(
            f"{raider.character_name} has no Sim Spec set: configure one in "
            "/raid/'s Roster tab."
        )
    if (raider.wow_class, spec_name) not in HEALER_SPEC_TILES:
        raise QeNonHealerSpecError(
            f"{raider.character_name} is {spec_name} {raider.wow_class}: QE Live's Upgrade "
            "Finder only supports healer specs, not run."
        )
    if raider.race is None or raider.level is None or not gear_rows:
        raise QeSimFailedError(
            f"{raider.character_name} has no synced gear/profile data yet: wait for the "
            "nightly sync or use Refresh Gear on /raid/'s BIS tab."
        )


def _is_healer_raider(raider: Raider) -> bool:
    """True if `raider.sim_spec` is set and is one of QE Live's 7 supported healer specs (see
    bot.qe_automation.HEALER_SPEC_TILES). Used to pre-filter the default all-healers flow's
    candidate list (see main()) so a DPS/tank raider, or one with no sim_spec set, is never
    enumerated, run, or shown at all: previously such a raider was included and then produced a
    "skipped" result, which cluttered /admin/'s run summary with one row per non-healer raider on
    the roster for no useful signal (an officer testing a specific non-healer raider via "raider"
    mode still gets a clear QeNonHealerSpecError/QeMissingSimSpecError, since that path
    deliberately doesn't use this filter).
    """
    return (
        raider.sim_spec is not None
        and (raider.wow_class, raider.sim_spec) in HEALER_SPEC_TILES
    )


def _partition_healers(
    raiders: list[Raider], gear_by_raider: dict[int, list[RaiderCurrentGear]]
) -> tuple[list[Raider], list[tuple[Raider, str, bool]]]:
    """Splits `raiders` into those that pass _raider_precheck and those that don't (raider,
    message, benign): mirrors Raidbots automation's _partition_simmable_raiders, simpler since
    there's only one "job" per raider here, so a skip is recorded once, not once per job.
    """
    eligible = []
    skipped = []
    for raider in raiders:
        gear_rows = gear_by_raider.get(raider.id, [])
        try:
            _raider_precheck(raider, gear_rows)
        except (QeMissingSimSpecError, QeNonHealerSpecError) as exc:
            skipped.append((raider, str(exc), True))
        except QeSimFailedError as exc:
            skipped.append((raider, str(exc), False))
        else:
            eligible.append(raider)
    return eligible, skipped


async def _gear_snapshot_by_raider(
    session: AsyncSession, raider_ids: list[int]
) -> dict[int, list[dict]]:
    """Loads every QeGearSnapshot for `raider_ids` up front, grouped by raider_id: same
    rationale as Raidbots automation's _gear_snapshots_by_raider (the session closes before the
    Playwright loop runs).
    """
    rows = list(
        await session.scalars(
            select(QeGearSnapshot).where(QeGearSnapshot.raider_id.in_(raider_ids))
        )
    )
    return {row.raider_id: row.gear_signature for row in rows}


async def _record_result(
    run_id: int, raider_name: str, ok: bool, error: str | None, benign: bool = False
) -> None:
    """Mirrors Raidbots automation's _record_result, minus the job_key dimension: one result
    per raider, not per (raider, job).
    """
    async with AsyncSessionLocal() as session:
        run = await session.get(QeUpgradeFinderRun, run_id)
        run.completed += 1 if ok else 0
        if not ok:
            if benign:
                run.skipped += 1
            else:
                run.failed += 1
        run.results = [
            *run.results,
            {"raider": raider_name, "ok": ok, "error": error, "benign": benign},
        ]
        await session.commit()
    if not error:
        log.info("%s: QE Live result ingested.", raider_name)
    elif benign:
        log.info("%s: %s", raider_name, error)
    else:
        log.warning("%s: %s", raider_name, error)


async def _set_status(run_id: int, current_raider_name: str) -> None:
    async with AsyncSessionLocal() as session:
        run = await session.get(QeUpgradeFinderRun, run_id)
        run.current_raider_name = current_raider_name[:50]
        await session.commit()


async def _record_gear_refresh(
    run_id: int, raider_name: str, ok: bool, error: str | None
) -> None:
    """Mirrors Raidbots automation's _record_gear_refresh: records whether
    _refresh_raider_gear's live Blizzard armory re-fetch succeeded for one raider, so /admin/
    can show it alongside that raider's result, same as DroptimizerSimRun.gear_refresh.
    """
    async with AsyncSessionLocal() as session:
        run = await session.get(QeUpgradeFinderRun, run_id)
        run.gear_refresh = [
            *run.gear_refresh,
            {"raider": raider_name, "ok": ok, "error": error},
        ]
        await session.commit()


async def _refresh_raider_gear(
    run_id: int,
    raider: Raider,
    gear_by_raider: dict[int, list[RaiderCurrentGear]],
    token: str,
) -> None:
    """Mirrors Raidbots automation's _refresh_raider_gear: re-fetches `raider`'s
    currently-equipped gear and race/level from the Blizzard armory right before their run
    submits, rather than trusting whatever the last nightly sync captured -- gear can change
    between the nightly sync and whenever this run happens, and a submitted-to-QE-Live profile
    should reflect what's actually equipped right now, not a stale snapshot (a stale off_hand
    row surviving a weapon swap was confirmed live to produce an invalid gear combination QE
    Live's own Import Gear then rejected outright, timing out every later step of the run).

    Mutates `raider` in place and updates `gear_by_raider[raider.id]` in place. A failed refresh
    is logged, recorded via _record_gear_refresh, and swallowed rather than aborting this
    raider's run: falls back to whatever gear was already loaded from the last nightly sync.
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


async def _ingest_qe_result(
    session: AsyncSession,
    raider: Raider,
    payload: dict,
    slot_items: list[dict],
    raid_difficulty: str,
    report_id: str | None,
) -> None:
    """Resolves `simmed_at` from `payload` (best-effort, may be `{}`, see
    submit_and_capture_result) and delegates the actual upsert to
    web/routers/raid.py:_upsert_qe_sim: shared with that module's own manual-paste flow
    (_ingest_qe_report) so both ingestion paths write QeUpgradeFinderSim identically, same
    reuse pattern as scripts/run_raidbots_sims.py importing _ingest_droptimizer. `raid_difficulty`
    ("mythic"/"heroic") is threaded straight through to _upsert_qe_sim: see that function's
    docstring for how the two difficulties' raid items coexist in one row. `report_id` (from the
    "% Upgrade" pass's own submit_and_capture_result, best-effort/may be None) stamps
    mythic_report_id/heroic_report_id.
    """
    try:
        simmed_at = parsedate_to_datetime(payload["timeCreated"])
    except (KeyError, TypeError, ValueError):
        simmed_at = datetime.now(timezone.utc)
    await _upsert_qe_sim(
        session,
        raider,
        simmed_at,
        payload.get("ufSettings", {}),
        slot_items,
        raid_difficulty,
        report_id,
    )
    await session.commit()


async def _record_gear_snapshot(raider_id: int, gear_signature: list[dict]) -> None:
    """Upserts the gear signature actually submitted for `raider_id` once its result has been
    confirmed ingested: mirrors Raidbots automation's _record_gear_snapshot, simpler (no
    job_key). Written only here, not at submission time, same rationale as the Raidbots version.
    """
    async with AsyncSessionLocal() as session:
        existing = await session.scalar(
            select(QeGearSnapshot).where(QeGearSnapshot.raider_id == raider_id)
        )
        now = datetime.now(timezone.utc)
        if existing is None:
            session.add(
                QeGearSnapshot(
                    raider_id=raider_id, gear_signature=gear_signature, simmed_at=now
                )
            )
        else:
            existing.gear_signature = gear_signature
            existing.simmed_at = now
        await session.commit()


def _retry_targets(source_run: QeUpgradeFinderRun) -> set[str]:
    """Character names that failed non-benignly on `source_run`: see main()'s "retry" mode."""
    return {
        entry["raider"]
        for entry in source_run.results
        if not entry["ok"] and not entry.get("benign")
    }


async def main(run_id: int, mode: str | None = None, target: str | None = None) -> None:
    skipped_raiders: list[tuple[Raider, str, bool]] = []

    async with AsyncSessionLocal() as session:
        run = await session.get(QeUpgradeFinderRun, run_id)
        if run is None:
            log.error("QeUpgradeFinderRun %s not found.", run_id)
            return

        if mode == "raider":
            raider = await session.scalar(
                select(Raider).where(Raider.character_name == target)
            )
            if raider is None:
                log.error("Test raider %r not found.", target)
                run.status = "failed"
                await session.commit()
                return
            candidates = [raider]
        elif mode == "retry":
            source_run = await session.get(QeUpgradeFinderRun, int(target))
            if source_run is None:
                log.error("Source run %s not found.", target)
                run.status = "failed"
                await session.commit()
                return
            names = _retry_targets(source_run)
            candidates = list(
                await session.scalars(
                    select(Raider).where(Raider.character_name.in_(names))
                )
            )
            if not candidates:
                log.error("No retryable failures found for run %s.", target)
                run.status = "failed"
                await session.commit()
                return
        else:
            candidates = [
                r for r in await _active_linked_raiders(session) if _is_healer_raider(r)
            ]

        gear_by_raider = await _gear_by_raider(session, [r.id for r in candidates])
        gear_snapshot_by_raider = await _gear_snapshot_by_raider(
            session, [r.id for r in candidates]
        )
        crafted_stats_by_class_spec = await _crafted_stats_by_class_spec(session)
        eligible, skipped_raiders = _partition_healers(candidates, gear_by_raider)
        run.total = len(candidates)
        await session.commit()

    # Recorded up front, synchronously, before the browser even launches: same rationale as
    # Raidbots automation's equivalent block.
    for skipped_raider, message, benign in skipped_raiders:
        await _record_result(
            run_id, skipped_raider.character_name, False, message, benign=benign
        )

    try:
        item_token = await get_token()
    except httpx.HTTPError as exc:
        log.warning(
            "Could not get a Blizzard token: results will show no tier badges, and gear "
            "won't be refreshed before each raider's run (last-synced gear will be used "
            "instead): %s",
            exc,
        )
        item_token = None

    tier_cache: dict[int, bool] = {}
    run_status = "done"
    try:
        async with (
            async_playwright() as playwright,
            httpx.AsyncClient(timeout=15) as item_client,
        ):
            for raider in eligible:
                existing_signature = gear_snapshot_by_raider.get(raider.id)
                await _set_status(run_id, f"Submitting {raider.character_name}")

                if item_token is not None:
                    await _refresh_raider_gear(
                        run_id, raider, gear_by_raider, item_token
                    )
                gear_rows = gear_by_raider.get(raider.id, [])

                try:
                    _raider_precheck(raider, gear_rows)
                    gear_signature = _gear_signature(gear_rows)
                    if (
                        existing_signature is not None
                        and gear_signature == existing_signature
                    ):
                        raise QeGearUnchangedError(
                            f"{raider.character_name}'s gear hasn't changed since the last "
                            "QE Live run, skipped."
                        )

                    raw_text = _raider_simc_text(raider, gear_rows, None)
                    preferred_stats = crafted_stats_by_class_spec.get(
                        (raider.wow_class, raider.sim_spec)
                    )
                    # Fresh browser per raider -- see module docstring for why.
                    browser = await playwright.chromium.launch()
                    context = await browser.new_context(
                        user_agent=BROWSER_USER_AGENT, viewport=BROWSER_VIEWPORT
                    )
                    # One QE Live run per RAID_DIFFICULTIES entry ("Mythic" then "Heroic"), all
                    # within the same onboarded/gear-imported context: QE Live's Raid Difficulty
                    # picker is confirmed single-select (see bot/qe_automation.py:
                    # _select_raid_difficulty), so a single run no longer covers both the way an
                    # earlier version of this automation assumed. Gear is imported once, not once
                    # per difficulty: only the Upgrade Finder's difficulty tile and the resulting
                    # raid candidates differ between the two runs, not the character's gear.
                    difficulty_results: list[
                        tuple[str, dict, list[dict], str | None]
                    ] = []
                    try:
                        page = await context.new_page()
                        await onboard_if_needed(page, raider.wow_class, raider.sim_spec)
                        await import_gear(page, raw_text)
                        for raid_difficulty in RAID_DIFFICULTIES:
                            await configure_upgrade_finder(
                                page, raid_difficulty, preferred_stats
                            )
                            payload, report_id = await submit_and_capture_result(page)
                            slot_items = await scrape_upgrades_by_slot(page)
                            slot_items = await annotate_tier(
                                slot_items, tier_cache, item_client, item_token
                            )

                            # A 2nd pass over the same raid_difficulty/gear, switching Optional
                            # Settings' "Upgrade Finder" dropdown to "Show HPS" (see
                            # bot.qe_automation.UPGRADE_FINDER_DISPLAY_MODES): item ids are
                            # confirmed live identical between the two passes (same candidate
                            # set, only the displayed value differs), so this is a plain merge
                            # by item_id, not a fresh candidate list to reconcile.
                            await configure_upgrade_finder(
                                page,
                                raid_difficulty,
                                preferred_stats,
                                display_mode="Show HPS",
                            )
                            await submit_and_capture_result(page)
                            hps_items = await scrape_upgrades_by_slot(page)
                            hps_by_item_id = {
                                item["item_id"]: item["perc_diff"] for item in hps_items
                            }
                            slot_items = [
                                {
                                    **item,
                                    "hps_diff": hps_by_item_id.get(
                                        item["item_id"], 0.0
                                    ),
                                }
                                for item in slot_items
                            ]

                            difficulty_results.append(
                                (
                                    raid_difficulty.lower(),
                                    payload,
                                    slot_items,
                                    report_id,
                                )
                            )
                    finally:
                        await context.close()
                        await browser.close()
                except (
                    QeNonHealerSpecError,
                    QeMissingSimSpecError,
                    QeGearUnchangedError,
                ) as exc:
                    await _record_result(
                        run_id, raider.character_name, False, str(exc), benign=True
                    )
                except QeSimFailedError as exc:
                    await _record_result(run_id, raider.character_name, False, str(exc))
                except Exception as exc:  # noqa: BLE001 - one raider's failure must not abort the run
                    await _record_result(
                        run_id,
                        raider.character_name,
                        False,
                        f"Unexpected error: {exc}",
                    )
                else:
                    async with AsyncSessionLocal() as session:
                        fresh_raider = await session.get(Raider, raider.id)
                        for (
                            raid_difficulty,
                            payload,
                            slot_items,
                            report_id,
                        ) in difficulty_results:
                            await _ingest_qe_result(
                                session,
                                fresh_raider,
                                payload,
                                slot_items,
                                raid_difficulty,
                                report_id,
                            )
                    await _record_gear_snapshot(raider.id, gear_signature)
                    await _record_result(run_id, raider.character_name, True, None)

                await asyncio.sleep(
                    random.uniform(
                        SUBMIT_STAGGER_MIN_SECONDS, SUBMIT_STAGGER_MAX_SECONDS
                    )
                )
    except Exception:
        log.exception("QE Live upgrade finder run %s failed", run_id)
        run_status = "failed"
        raise
    finally:
        async with AsyncSessionLocal() as session:
            run = await session.get(QeUpgradeFinderRun, run_id)
            run.status = run_status
            run.current_raider_name = None
            run.finished_at = datetime.now(timezone.utc)
            await session.commit()

    print(
        f"QE Live upgrade finder run {run_id} finished: "
        f"{run.completed} succeeded, {run.failed} failed.",
        flush=True,
    )


if __name__ == "__main__":
    arg_mode = sys.argv[2] if len(sys.argv) > 2 else None
    arg_target = sys.argv[3] if len(sys.argv) > 3 else None
    asyncio.run(main(int(sys.argv[1]), arg_mode, arg_target))
