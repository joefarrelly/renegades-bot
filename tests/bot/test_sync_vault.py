from datetime import date, datetime, timezone

from bot.cogs.sync_vault import _dungeon_clears_this_week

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
