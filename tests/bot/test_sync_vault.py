import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.cogs import sync_vault as sync_vault_module
from bot.cogs.sync_vault import (
    SyncVault,
    _dungeon_clears_this_week,
    _fold_previous_week_runs,
    _merge_dungeon_clears,
    _merge_mplus_runs,
    _mplus_runs_this_week,
    sync_vault,
)
from bot.raiderio_client import WeeklyMplusRuns
from shared.models import Raider, WeeklyVault
from shared.vault import LONDON, RESET_TIME, current_week_start

_WEEK_START = date(2026, 8, 12)  # Wednesday
_IN_WINDOW_MS = int(
    datetime(2026, 8, 13, 12, 0, tzinfo=timezone.utc).timestamp() * 1000
)
_BEFORE_WINDOW_MS = int(
    datetime(2026, 8, 11, 12, 0, tzinfo=timezone.utc).timestamp() * 1000
)


def _enc(dungeon_name: str, difficulty: str, timestamp_ms: int | None) -> dict:
    return {
        "dungeon_name": dungeon_name,
        "difficulty_type": difficulty,
        "last_kill_timestamp": timestamp_ms,
    }


def test_dungeon_clears_this_week_includes_season_pool_dungeon() -> None:
    encounters = [_enc("Murder Row", "HEROIC", _IN_WINDOW_MS)]
    assert _dungeon_clears_this_week(encounters, _WEEK_START) == [
        {"dungeon_name": "Murder Row", "difficulty": "HEROIC"}
    ]


def test_dungeon_clears_this_week_excludes_dungeon_outside_season_pool() -> None:
    encounters = [_enc("Some Old Expansion Dungeon", "HEROIC", _IN_WINDOW_MS)]
    assert _dungeon_clears_this_week(encounters, _WEEK_START) == []


def test_dungeon_clears_this_week_excludes_clear_before_window() -> None:
    encounters = [_enc("Murder Row", "HEROIC", _BEFORE_WINDOW_MS)]
    assert _dungeon_clears_this_week(encounters, _WEEK_START) == []


def test_dungeon_clears_this_week_excludes_never_killed_encounter() -> None:
    encounters = [_enc("Murder Row", "HEROIC", None)]
    assert _dungeon_clears_this_week(encounters, _WEEK_START) == []


def test_dungeon_clears_this_week_groups_by_dungeon_and_difficulty() -> None:
    # Several boss encounters from the same dungeon run: the group's clear time is the latest
    # of them, and it collapses to one entry per (dungeon, difficulty).
    encounters = [
        _enc("Murder Row", "HEROIC", _IN_WINDOW_MS - 1000),
        _enc("Murder Row", "HEROIC", _IN_WINDOW_MS),
    ]
    assert _dungeon_clears_this_week(encounters, _WEEK_START) == [
        {"dungeon_name": "Murder Row", "difficulty": "HEROIC"}
    ]


def test_dungeon_clears_this_week_keeps_difficulties_separate() -> None:
    encounters = [
        _enc("Murder Row", "NORMAL", _IN_WINDOW_MS),
        _enc("Murder Row", "HEROIC", _IN_WINDOW_MS),
        _enc("Murder Row", "MYTHIC", _IN_WINDOW_MS),
    ]
    clears = _dungeon_clears_this_week(encounters, _WEEK_START)
    assert {(c["dungeon_name"], c["difficulty"]) for c in clears} == {
        ("Murder Row", "NORMAL"),
        ("Murder Row", "HEROIC"),
        ("Murder Row", "MYTHIC"),
    }


def _run(dungeon_name: str, level: int, timestamp_ms: int) -> dict:
    return {
        "dungeon_name": dungeon_name,
        "keystone_level": level,
        "completed_timestamp": timestamp_ms,
    }


def test_merge_mplus_runs_unions_runs_unique_to_each_source() -> None:
    blizzard_runs = [_run("Murder Row", 10, 1000)]
    raiderio_runs = [_run("Kings' Rest", 10, 2000)]
    merged = _merge_mplus_runs(blizzard_runs, raiderio_runs)
    assert {(r["dungeon_name"], r["completed_timestamp"]) for r in merged} == {
        ("Murder Row", 1000),
        ("Kings' Rest", 2000),
    }


def test_merge_mplus_runs_dedupes_same_run_seen_by_both_sources() -> None:
    blizzard_runs = [_run("Murder Row", 10, 1000)]
    raiderio_runs = [_run("Murder Row", 10, 1000)]
    merged = _merge_mplus_runs(blizzard_runs, raiderio_runs)
    assert len(merged) == 1


def test_merge_mplus_runs_dedupes_same_run_reported_a_second_apart() -> None:
    # The real bug (Fazzbloom, 2026-09-04): Blizzard and raider.io reported the exact same
    # Kings' Rest/Temple of Sethraliss completions 1000ms apart, so an exact-timestamp key let
    # both through as if they were two separate runs.
    blizzard_runs = [_run("Kings' Rest", 12, 1_788_369_456_000)]
    raiderio_runs = [_run("Kings' Rest", 12, 1_788_369_457_000)]
    merged = _merge_mplus_runs(blizzard_runs, raiderio_runs)
    assert len(merged) == 1
    assert merged[0]["completed_timestamp"] == 1_788_369_456_000


def test_merge_mplus_runs_keeps_separate_completions_of_same_dungeon() -> None:
    # Two real, separate completions of the same dungeon at the same level this week (confirmed
    # possible live), minutes apart -- well outside MPLUS_RUN_DEDUPE_WINDOW_MS, so both survive.
    blizzard_runs = [_run("Kings' Rest", 10, 1_000), _run("Kings' Rest", 10, 400_000)]
    merged = _merge_mplus_runs(blizzard_runs, [])
    assert len(merged) == 2


def test_merge_mplus_runs_empty_sources() -> None:
    assert _merge_mplus_runs([], []) == []


def test_merge_mplus_runs_folds_new_runs_into_stored_row() -> None:
    stored = [_run("Murder Row", 10, 1000)]
    fresh = [_run("Kings' Rest", 12, 2000)]
    merged = _merge_mplus_runs(stored, fresh)
    assert {(r["dungeon_name"], r["completed_timestamp"]) for r in merged} == {
        ("Murder Row", 1000),
        ("Kings' Rest", 2000),
    }


def test_merge_mplus_runs_keeps_stored_row_when_fresh_source_is_empty() -> None:
    # The reset-window bug: a sync after Blizzard's period rolled but before this stopped being
    # current_week_start()'s row used to overwrite a full week's runs with the empty source.
    stored = [_run("Murder Row", 10, 1000), _run("Kings' Rest", 11, 2000)]
    assert _merge_mplus_runs(stored, []) == stored


def test_merge_mplus_runs_stored_row_wins_tie() -> None:
    stored = [_run("Murder Row", 12, 1000)]
    fresh = [_run("Murder Row", 2, 1000)]  # same key, downgraded level
    assert _merge_mplus_runs(stored, fresh) == stored


def test_merge_mplus_runs_dedupe_window_is_exclusive_boundary() -> None:
    from bot.cogs.sync_vault import MPLUS_RUN_DEDUPE_WINDOW_MS

    at_boundary = [
        _run("Murder Row", 10, 1000),
        _run("Murder Row", 10, 1000 + MPLUS_RUN_DEDUPE_WINDOW_MS),
    ]
    assert len(_merge_mplus_runs(at_boundary, [])) == 1

    past_boundary = [
        _run("Murder Row", 10, 1000),
        _run("Murder Row", 10, 1000 + MPLUS_RUN_DEDUPE_WINDOW_MS + 1),
    ]
    assert len(_merge_mplus_runs(past_boundary, [])) == 2


def test_merge_dungeon_clears_unions_and_dedupes_by_dungeon_and_difficulty() -> None:
    stored = [{"dungeon_name": "Murder Row", "difficulty": "HEROIC"}]
    fresh = [
        {"dungeon_name": "Murder Row", "difficulty": "HEROIC"},
        {"dungeon_name": "Kings' Rest", "difficulty": "MYTHIC"},
    ]
    merged = _merge_dungeon_clears(stored, fresh)
    assert {(c["dungeon_name"], c["difficulty"]) for c in merged} == {
        ("Murder Row", "HEROIC"),
        ("Kings' Rest", "MYTHIC"),
    }


def test_merge_dungeon_clears_keeps_stored_row_when_fresh_source_is_empty() -> None:
    stored = [{"dungeon_name": "Murder Row", "difficulty": "HEROIC"}]
    assert _merge_dungeon_clears(stored, []) == stored


def test_mplus_runs_this_week_keeps_run_in_window() -> None:
    runs = [_run("Murder Row", 10, _IN_WINDOW_MS)]
    assert _mplus_runs_this_week(runs, _WEEK_START) == runs


def test_mplus_runs_this_week_drops_stale_run_from_before_reset() -> None:
    # Confirmed live 2026-08-26: Blizzard's current_period.best_runs can still return the
    # previous week's runs verbatim (same timestamp) right after reset, for a raider whose
    # profile data hasn't refreshed since then.
    runs = [_run("Murder Row", 10, _BEFORE_WINDOW_MS)]
    assert _mplus_runs_this_week(runs, _WEEK_START) == []


_PREVIOUS_WEEK_START = date(2026, 8, 5)  # Wednesday before _WEEK_START
_PREVIOUS_WEEK_RUN_MS = int(
    datetime(2026, 8, 10, 21, 0, tzinfo=timezone.utc).timestamp() * 1000
)


async def _raider_with_previous_week_row(
    session: AsyncSession, stored_runs: list[dict]
) -> Raider:
    raider = Raider(
        character_name=f"VaultTest{uuid4().hex[:8]}",
        realm_slug="shattered-hand",
        wow_class="Priest",
    )
    session.add(raider)
    await session.flush()
    session.add(
        WeeklyVault(
            raider_id=raider.id,
            week_start=_PREVIOUS_WEEK_START,
            mplus_runs=stored_runs,
            synced_at=datetime(2026, 8, 12, 4, 0, tzinfo=timezone.utc),
        )
    )
    await session.flush()
    return raider


async def _stored_runs(session: AsyncSession, raider: Raider) -> list[dict]:
    row = await session.scalar(
        select(WeeklyVault).where(
            WeeklyVault.raider_id == raider.id,
            WeeklyVault.week_start == _PREVIOUS_WEEK_START,
        )
    )
    assert row is not None
    return row.mplus_runs


async def test_fold_previous_week_runs_adds_late_run_to_last_weeks_row(
    session: AsyncSession,
) -> None:
    stored = [_run("Murder Row", 10, _PREVIOUS_WEEK_RUN_MS)]
    late = _run("Voidscar Arena", 10, _PREVIOUS_WEEK_RUN_MS + 3_600_000)
    raider = await _raider_with_previous_week_row(session, stored)

    await _fold_previous_week_runs(session, raider.id, _WEEK_START, [stored[0], late])

    assert await _stored_runs(session, raider) == [stored[0], late]


async def test_fold_previous_week_runs_ignores_run_outside_last_week(
    session: AsyncSession,
) -> None:
    raider = await _raider_with_previous_week_row(session, [])

    await _fold_previous_week_runs(
        session, raider.id, _WEEK_START, [_run("Murder Row", 10, _IN_WINDOW_MS)]
    )

    assert await _stored_runs(session, raider) == []


async def test_fold_previous_week_runs_never_creates_a_row(
    session: AsyncSession,
) -> None:
    raider = Raider(
        character_name=f"VaultTest{uuid4().hex[:8]}",
        realm_slug="shattered-hand",
        wow_class="Priest",
    )
    session.add(raider)
    await session.flush()

    await _fold_previous_week_runs(
        session, raider.id, _WEEK_START, [_run("Murder Row", 10, _PREVIOUS_WEEK_RUN_MS)]
    )

    rows = await session.scalars(
        select(WeeklyVault).where(WeeklyVault.raider_id == raider.id)
    )
    assert list(rows) == []


def _use_test_session(monkeypatch: pytest.MonkeyPatch, session: AsyncSession) -> None:
    """Points sync_vault()'s own AsyncSessionLocal at the rolled-back test session."""

    @asynccontextmanager
    async def _factory() -> AsyncIterator[AsyncSession]:
        yield session

    monkeypatch.setattr(sync_vault_module, "AsyncSessionLocal", _factory)


def _stub_fetches(
    monkeypatch: pytest.MonkeyPatch,
    failing_name: str = "",
    *,
    completed_quest_ids: frozenset[int] = frozenset(),
    last_login: datetime | None = None,
) -> None:
    """Every Blizzard/raider.io fetch returns an empty result, except the raid encounters fetch
    for `failing_name`, which drops its connection mid-response like the live incident did, and
    the quests/completed and last-login fetches, which return the given values.
    """

    async def _token() -> str:
        return "token"

    async def _raid_encounters(client, token, realm, name) -> list[dict]:
        if name == failing_name:
            raise httpx.RemoteProtocolError("peer closed connection")
        return []

    async def _empty_list(*args) -> list[dict]:
        return []

    async def _empty_dict(*args) -> dict:
        return {}

    async def _completed_quests(*args) -> set[int]:
        return set(completed_quest_ids)

    async def _last_login(*args) -> datetime | None:
        return last_login

    async def _raiderio(*args) -> WeeklyMplusRuns:
        return WeeklyMplusRuns(this_week=[], previous_week=[])

    monkeypatch.setattr(sync_vault_module, "get_token", _token)
    monkeypatch.setattr(
        sync_vault_module, "fetch_character_raid_encounters", _raid_encounters
    )
    monkeypatch.setattr(
        sync_vault_module, "fetch_character_mplus_current_period", _empty_list
    )
    monkeypatch.setattr(
        sync_vault_module, "fetch_character_mplus_weekly_runs", _raiderio
    )
    monkeypatch.setattr(
        sync_vault_module, "fetch_character_dungeon_encounters", _empty_list
    )
    monkeypatch.setattr(
        sync_vault_module, "fetch_character_achievement_statistics", _empty_dict
    )
    monkeypatch.setattr(
        sync_vault_module, "fetch_character_completed_quest_ids", _completed_quests
    )
    monkeypatch.setattr(sync_vault_module, "fetch_character_last_login", _last_login)


async def _linked_raider(session: AsyncSession) -> Raider:
    raider = Raider(
        character_name=f"VaultTest{uuid4().hex[:8]}",
        realm_slug="shattered-hand",
        wow_class="Priest",
        discord_id=str(uuid4().int)[:18],
        is_active=True,
    )
    session.add(raider)
    await session.flush()
    return raider


async def test_sync_vault_skips_raider_on_dropped_connection_and_keeps_stored_row(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    failing = await _linked_raider(session)
    healthy = await _linked_raider(session)
    stored_kills = [{"boss_name": "Some Boss", "difficulty": "MYTHIC"}]
    stored_synced_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    session.add(
        WeeklyVault(
            raider_id=failing.id,
            week_start=current_week_start(),
            raid_kills=stored_kills,
            synced_at=stored_synced_at,
        )
    )
    await session.flush()
    _use_test_session(monkeypatch, session)
    _stub_fetches(monkeypatch, failing_name=failing.character_name)

    checked, updated = await sync_vault()

    assert updated == checked - 1
    failing_row = await session.scalar(
        select(WeeklyVault).where(
            WeeklyVault.raider_id == failing.id,
            WeeklyVault.week_start == current_week_start(),
        )
    )
    assert failing_row is not None
    assert failing_row.raid_kills == stored_kills
    assert failing_row.synced_at == stored_synced_at
    healthy_row = await session.scalar(
        select(WeeklyVault).where(
            WeeklyVault.raider_id == healthy.id,
            WeeklyVault.week_start == current_week_start(),
        )
    )
    assert healthy_row is not None


async def test_checks_sync_loop_survives_a_failed_run(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def _boom() -> None:
        raise httpx.RemoteProtocolError("peer closed connection")

    monkeypatch.setattr(sync_vault_module, "run_checks_sync", _boom)

    with caplog.at_level(logging.ERROR, logger=sync_vault_module.log.name):
        await SyncVault.sync_loop.coro(None)

    assert "Checks sync failed" in caplog.text


def test_world_clears_credits_labyrinth_fully_against_a_pre_labyrinth_baseline() -> (
    None
):
    # This week's baselines were captured before the Labyrinth entries existed.
    baseline = [{"name": "The Grudge Pit clears", "quantity": 22}]
    delve_stats = [
        {"name": "The Grudge Pit clears", "quantity": 22},
        {"name": "Kindo'jan's Labyrinth delves", "quantity": 4},
        {"name": "Kindo'jan kills", "quantity": 1},
    ]
    assert sync_vault_module._world_clears_this_week(delve_stats, baseline) == [
        {"delve": "Kindo'jan's Labyrinth delves", "count": 4},
        {"delve": "Kindo'jan kills", "count": 1},
    ]


_RESET = datetime(2026, 8, 12, 5, 0, tzinfo=timezone.utc)  # 06:00 BST on _WEEK_START


@pytest.mark.parametrize(
    ("last_login", "expected"),
    [
        (None, False),
        (_RESET - timedelta(seconds=1), False),
        (_RESET, True),
        (_RESET + timedelta(days=2), True),
    ],
)
def test_played_since_reset(last_login: datetime | None, expected: bool) -> None:
    assert sync_vault_module._played_since_reset(last_login, _WEEK_START) is expected


def _this_weeks_reset() -> datetime:
    return datetime.combine(current_week_start(), RESET_TIME, tzinfo=LONDON)


_PREY_ID, _PREY_NAME = next(iter(sync_vault_module._PREY_QUEST_IDS.items()))
_HARANIR_ONE_TIME_ID = next(iter(sync_vault_module._HARANIR_ONE_TIME_IDS))


async def _this_weeks_row(session: AsyncSession, raider: Raider) -> WeeklyVault:
    row = await session.scalar(
        select(WeeklyVault).where(
            WeeklyVault.raider_id == raider.id,
            WeeklyVault.week_start == current_week_start(),
        )
    )
    assert row is not None
    return row


async def test_sync_vault_ignores_last_weeks_quests_before_first_login_since_reset(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    raider = await _linked_raider(session)
    _use_test_session(monkeypatch, session)
    _stub_fetches(
        monkeypatch,
        completed_quest_ids=frozenset({_PREY_ID, _HARANIR_ONE_TIME_ID}),
        last_login=_this_weeks_reset() - timedelta(hours=12),
    )

    await sync_vault()

    row = await _this_weeks_row(session, raider)
    assert row.prey_clears == []
    assert row.haranir_clears == []
    assert row.haranir_baseline == [_HARANIR_ONE_TIME_ID]


async def test_sync_vault_credits_quests_once_logged_in_since_reset(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    raider = await _linked_raider(session)
    _use_test_session(monkeypatch, session)
    _stub_fetches(
        monkeypatch,
        completed_quest_ids=frozenset({_PREY_ID}),
        last_login=_this_weeks_reset() + timedelta(minutes=1),
    )

    await sync_vault()

    row = await _this_weeks_row(session, raider)
    assert row.prey_clears == [{"quest_id": _PREY_ID, "name": _PREY_NAME}]
