from bot.cogs.logs import _ghost_spawn_points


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
