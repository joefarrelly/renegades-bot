"""Refreshes Boss.example_phases from each boss's most recently ingested pull, so the Position
Windows settings form (web/routers/settings.py) can populate its phase dropdowns straight from the
DB instead of a client-side fetch to a live WCL call -- wired into the nightly sync loop
(bot/cogs/sync_kills.py) rather than fetched on demand, so a boss nerf/tuning pass that shifts
phase timings is picked up automatically within a day instead of needing an officer to notice
and re-fetch it.
"""

import logging

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from bot.wcl_client import fetch_fight_phase_data, get_token
from shared.database import AsyncSessionLocal
from shared.models import Boss, Fight, WarcraftLogsReport

log = logging.getLogger(__name__)


async def sync_boss_example_phases() -> tuple[int, int]:
    """Returns (bosses_checked, bosses_updated)."""
    token = await get_token()
    checked = 0
    updated = 0

    async with AsyncSessionLocal() as session:
        bosses = list(await session.scalars(select(Boss)))
        async with httpx.AsyncClient() as client:
            for boss in bosses:
                checked += 1
                fight = await session.scalar(
                    select(Fight)
                    .join(
                        WarcraftLogsReport,
                        WarcraftLogsReport.id == Fight.report_id,
                    )
                    .where(func.lower(Fight.boss_name) == boss.name.lower())
                    .order_by(
                        WarcraftLogsReport.start_time.desc(), Fight.pull_number.desc()
                    )
                    .options(selectinload(Fight.report))
                )
                if fight is None:
                    continue

                try:
                    phase_data = await fetch_fight_phase_data(
                        client, token, fight.report.report_code, fight.wcl_fight_id
                    )
                except httpx.HTTPError as exc:
                    log.warning("Phase fetch failed for boss %s: %s", boss.name, exc)
                    continue
                if phase_data is None or not phase_data["phaseTransitions"]:
                    continue

                fight_start_ms = phase_data["phaseTransitions"][0]["startTime"]
                boss.example_phases = [
                    {
                        "id": t["id"],
                        "seconds": round((t["startTime"] - fight_start_ms) / 1000),
                    }
                    for t in phase_data["phaseTransitions"]
                ]
                updated += 1

        await session.commit()

    return checked, updated
