import pytest

from scripts.refresh_upgrade_bonuses import build_lookup


def _step(name: str, level: int, season_id: int | None) -> dict:
    upgrade = {"name": name, "level": level, "max": 6}
    if season_id is not None:
        upgrade["seasonId"] = season_id
    return {"upgrade": upgrade}


def test_build_lookup_keeps_only_the_newest_season_and_track_venomforged() -> None:
    lookup = build_lookup(
        {
            "100": _step("Myth", 1, 30),
            "200": _step("Myth", 2, 37),
            "201": _step("Hero", 6, 37),
            "300": _step("Legacy", 1, None),
            "400": {"tag": "Ascendant Venomforged: Hero"},
            "401": {"tag": "Ascendant Venomforged"},
            "402": {"tag": "Heroic"},
        }
    )
    assert lookup == {
        "season_id": 37,
        "steps": {
            "200": {"track": "Myth", "level": 2, "max": 6},
            "201": {"track": "Hero", "level": 6, "max": 6},
        },
        "venomforged": {"400": "Hero"},
    }


def test_build_lookup_fails_loudly_without_any_upgrade_bonuses() -> None:
    with pytest.raises(SystemExit, match="format changed"):
        build_lookup({"1": {"tag": "Heroic"}, "2": _step("Old", 1, None)})
