"""Tests for bot/wcl_reanalyze.py against the rolled-back dev Postgres session.

Every reanalyze_fights() call here is scoped with `report_id`: unscoped, it would reprocess every
real fight already in the dev DB.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import bot.wcl_reanalyze as reanalyze_module
from shared.models import (
    Fight,
    FightAbilityUsage,
    FightRawEvents,
    TrackedAbility,
    WarcraftLogsReport,
)

STALE = {"stale": True}


@pytest.fixture(autouse=True)
def _use_test_session(monkeypatch: pytest.MonkeyPatch, session: AsyncSession) -> None:
    """Points the module's own AsyncSessionLocal at the rolled-back test session."""

    @asynccontextmanager
    async def _factory() -> AsyncIterator[AsyncSession]:
        yield session

    monkeypatch.setattr(reanalyze_module, "AsyncSessionLocal", _factory)


async def _tracked_wall(session: AsyncSession) -> str:
    """A uniquely-named defensive TrackedAbility, so the dev DB's own rows can't collide."""
    name = f"Wall {uuid4().hex[:9]}"
    session.add(TrackedAbility(name=name, wow_class="Warrior", kind="defensive"))
    await session.flush()
    return name


async def _report(session: AsyncSession) -> WarcraftLogsReport:
    now = datetime.now(UTC)
    report = WarcraftLogsReport(
        report_code=f"rt{uuid4().hex[:12]}",
        title="Reanalyze Test",
        start_time=now,
        end_time=now,
        imported_at=now,
    )
    session.add(report)
    await session.flush()
    return report


async def _pull(
    session: AsyncSession,
    report: WarcraftLogsReport,
    casts: list[dict] | None,
    pull_number: int = 1,
) -> Fight:
    """A pull with a stale analysis; `casts=None` means no FightRawEvents row at all."""
    fight = Fight(
        report_id=report.id,
        wcl_fight_id=pull_number,
        boss_name="Nonexistent Boss",
        difficulty="Heroic",
        pull_number=pull_number,
        kill=False,
        duration_ms=60_000,
        analysis=STALE,
    )
    session.add(fight)
    await session.flush()
    if casts is not None:
        session.add(
            FightRawEvents(
                fight_id=fight.id,
                deaths=[],
                damage_taken=[],
                casts=casts,
                buffs=[],
                healing=[],
                player_details={
                    "tanks": [{"id": 1, "name": "Tankguy", "type": "Warrior"}]
                },
                debuffs=[],
                boss_casts=[],
                interrupts=[],
            )
        )
        await session.flush()
    return fight


def _cast(name: str, ts: int) -> dict:
    return {"sourceID": 1, "ability_name": name, "timestamp": ts, "type": "cast"}


async def _usage_names(session: AsyncSession, fight_id: int) -> list[str] | None:
    row = await session.scalar(
        select(FightAbilityUsage).where(FightAbilityUsage.fight_id == fight_id)
    )
    return None if row is None else [entry["name"] for entry in row.usage]


async def test_reanalyze_report_scope_updates_only_that_report(
    session: AsyncSession,
) -> None:
    wall = await _tracked_wall(session)
    target = await _report(session)
    other = await _report(session)
    fight = await _pull(session, target, [_cast(wall, 5_000)])
    no_raw = await _pull(session, target, None, pull_number=2)
    untouched = await _pull(session, other, [_cast(wall, 5_000)])

    updated, skipped = await reanalyze_module.reanalyze_fights(report_id=target.id)

    assert (updated, skipped) == (1, 1)
    await session.refresh(fight)
    await session.refresh(no_raw)
    await session.refresh(untouched)
    assert fight.analysis != STALE
    assert no_raw.analysis == STALE
    assert untouched.analysis == STALE
    assert await _usage_names(session, fight.id) == [wall]
    assert await _usage_names(session, untouched.id) is None


async def test_reanalyze_overwrites_existing_ability_usage(
    session: AsyncSession,
) -> None:
    wall = await _tracked_wall(session)
    report = await _report(session)
    fight = await _pull(session, report, [_cast(wall, 5_000)])
    session.add(FightAbilityUsage(fight_id=fight.id, usage=[{"name": "Old entry"}]))
    await session.flush()

    await reanalyze_module.reanalyze_fights(report_id=report.id)

    assert await _usage_names(session, fight.id) == [wall]


async def test_reanalyze_empty_report_is_a_no_op(session: AsyncSession) -> None:
    report = await _report(session)
    assert await reanalyze_module.reanalyze_fights(report_id=report.id) == (0, 0)


async def test_write_ability_usage_writes_only_usage(session: AsyncSession) -> None:
    wall = await _tracked_wall(session)
    report = await _report(session)
    fight = await _pull(
        session, report, [_cast(wall, 5_000), _cast("Untracked", 6_000)]
    )
    no_raw = await _pull(session, report, None, pull_number=2)

    await reanalyze_module.write_ability_usage([fight.id, no_raw.id, -1])

    assert await _usage_names(session, fight.id) == [wall]
    assert await _usage_names(session, no_raw.id) is None
    await session.refresh(fight)
    assert fight.analysis == STALE


async def test_write_ability_usage_empty_list_touches_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _fail(_session: AsyncSession) -> None:
        raise AssertionError("should not load context for no fights")

    monkeypatch.setattr(reanalyze_module, "load_context", _fail)
    await reanalyze_module.write_ability_usage([])
