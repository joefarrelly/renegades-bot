from bot.wcl_buffs import missing_buffs_for_fight

PLAYER_DETAILS = {
    "tanks": [{"id": 1, "name": "Alice", "type": "DeathKnight"}],
    "healers": [{"id": 2, "name": "Bob", "type": "Priest"}],
}

VANTUS_GROUP = {
    "label": "Vantus Rune",
    "ability_ids": [111],
    "boss_id": None,
    "tier_id": None,
}
BOSS_SCOPED_GROUP = {
    "label": "Boss-specific Rune",
    "ability_ids": [222],
    "boss_id": 5,
    "tier_id": None,
}
TIER_SCOPED_GROUP = {
    "label": "Raid-wide Buff",
    "ability_ids": [333],
    "boss_id": None,
    "tier_id": 7,
}


def test_returns_none_when_no_buff_tables_captured() -> None:
    assert (
        missing_buffs_for_fight(None, None, None, PLAYER_DETAILS, [VANTUS_GROUP])
        is None
    )
    assert (
        missing_buffs_for_fight(None, None, [], PLAYER_DETAILS, [VANTUS_GROUP]) is None
    )


def test_returns_none_when_no_roster() -> None:
    tables = [{"actor_id": 1, "auras": [{"guid": 111, "bands": [{"startTime": 0}]}]}]
    assert missing_buffs_for_fight(None, None, tables, [], [VANTUS_GROUP]) is None


def test_flags_player_missing_the_buff() -> None:
    tables = [
        {"actor_id": 1, "auras": [{"guid": 111, "bands": [{"startTime": 0}]}]},
        {"actor_id": 2, "auras": []},
    ]
    result = missing_buffs_for_fight(None, None, tables, PLAYER_DETAILS, [VANTUS_GROUP])
    assert result == [
        {"label": "Vantus Rune", "missing": [{"name": "Bob", "class": "Priest"}]}
    ]


def test_empty_bands_does_not_count_as_buffed() -> None:
    # A guid entry with no bands means the aura table mentions it but it was never actually up.
    tables = [
        {"actor_id": 1, "auras": [{"guid": 111, "bands": []}]},
        {"actor_id": 2, "auras": [{"guid": 111, "bands": [{"startTime": 0}]}]},
    ]
    result = missing_buffs_for_fight(None, None, tables, PLAYER_DETAILS, [VANTUS_GROUP])
    assert result[0]["missing"] == [{"name": "Alice", "class": "Death Knight"}]


def test_boss_scoped_group_only_applies_to_matching_boss() -> None:
    tables = [{"actor_id": 1, "auras": []}, {"actor_id": 2, "auras": []}]
    assert (
        missing_buffs_for_fight(5, None, tables, PLAYER_DETAILS, [BOSS_SCOPED_GROUP])
        != []
    )
    assert (
        missing_buffs_for_fight(999, None, tables, PLAYER_DETAILS, [BOSS_SCOPED_GROUP])
        == []
    )


def test_tier_scoped_group_applies_to_every_boss_in_that_raid() -> None:
    tables = [{"actor_id": 1, "auras": []}, {"actor_id": 2, "auras": []}]
    # Boss id differs (another boss in the same raid), tier id matches.
    assert (
        missing_buffs_for_fight(1, 7, tables, PLAYER_DETAILS, [TIER_SCOPED_GROUP]) != []
    )
    # Different raid entirely -- group shouldn't apply.
    assert (
        missing_buffs_for_fight(1, 999, tables, PLAYER_DETAILS, [TIER_SCOPED_GROUP])
        == []
    )


def test_no_applicable_groups_returns_empty_list_not_none() -> None:
    tables = [{"actor_id": 1, "auras": []}]
    result = missing_buffs_for_fight(
        999, None, tables, PLAYER_DETAILS, [BOSS_SCOPED_GROUP]
    )
    assert result == []


def test_ignores_buff_table_entries_not_in_current_roster() -> None:
    tables = [
        {"actor_id": 1, "auras": [{"guid": 111, "bands": [{"startTime": 0}]}]},
        {"actor_id": 999, "auras": [{"guid": 111, "bands": [{"startTime": 0}]}]},
    ]
    result = missing_buffs_for_fight(None, None, tables, PLAYER_DETAILS, [VANTUS_GROUP])
    # Bob (actor 2) still missing; actor 999's aura data can't credit anyone in the roster.
    assert result[0]["missing"] == [{"name": "Bob", "class": "Priest"}]
