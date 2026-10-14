import logging

import pytest

from bot.cogs.logs import _ghost_spawn_points, _stale_fights
from shared.models import Fight


def test_ghost_spawn_points_trims_to_fight_relative_position() -> None:
    events = [
        {
            "timestamp": 10_500,
            "type": "cast",
            "sourceID": 123,
            "sourceInstance": 4,
            "abilityGameID": 1285847,
            "resourceActor": 1,
            "x": 1164,
            "y": 113800,
            "facing": -558,
            "fight": 3,
        }
    ]
    assert _ghost_spawn_points(events, 10_000) == [
        {"timestamp": 500, "sourceID": 123, "sourceInstance": 4, "x": 1164, "y": 113800}
    ]


def test_ghost_spawn_points_drops_cast_without_position() -> None:
    events = [{"timestamp": 10_500, "sourceID": 123, "sourceInstance": 4}]
    assert _ghost_spawn_points(events, 10_000) == []


def _stored(*wcl_fight_ids: int) -> list[Fight]:
    return [Fight(wcl_fight_id=i) for i in wcl_fight_ids]


def _wcl(**encounter_by_id: int) -> list[dict]:
    return [{"id": int(k[1:]), "encounterID": v} for k, v in encounter_by_id.items()]


def test_stale_fights_returns_pull_reclassified_as_filler() -> None:
    stored = _stored(1, 2, 3)
    stale = _stale_fights("abc", stored, _wcl(f1=3001, f2=0, f3=3001))
    assert [f.wcl_fight_id for f in stale] == [2]


def test_stale_fights_treats_missing_fight_as_stale() -> None:
    stored = _stored(1, 2)
    stale = _stale_fights("abc", stored, _wcl(f1=3001))
    assert [f.wcl_fight_id for f in stale] == [2]


def test_stale_fights_allows_only_stored_pull_to_be_reset() -> None:
    stored = _stored(1)
    stale = _stale_fights("abc", stored, _wcl(f1=0))
    assert [f.wcl_fight_id for f in stale] == [1]


@pytest.mark.parametrize("wcl_fights", [_wcl(f1=0, f2=0, f3=0), []])
def test_stale_fights_refuses_to_wipe_every_stored_pull(
    wcl_fights: list[dict], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        assert _stale_fights("abc", _stored(1, 2, 3), wcl_fights) == []
    assert "skipping stale-fight cleanup" in caplog.text


def test_stale_fights_nothing_stale_when_all_still_encounters() -> None:
    assert _stale_fights("abc", _stored(1, 2), _wcl(f1=3001, f2=3001)) == []


def test_stale_fights_no_stored_pulls() -> None:
    assert _stale_fights("abc", [], _wcl(f1=3001)) == []
