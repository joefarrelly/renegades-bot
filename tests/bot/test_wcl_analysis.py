from bot.wcl_analysis import (
    active_debuffs_at,
    actors_from_player_details,
    analyze_fight,
    avoidable_damage_hits,
    build_actor_lookup,
    build_debuff_intervals_by_id,
    build_hp_samples_by_actor,
    dawn_crystal_violations,
    death_usage_entries,
    distinct_ability_names,
    fight_ability_usage,
    spaced_class_name,
)

ACTORS = [
    {"id": 1, "name": "Alice", "subType": "DeathKnight"},
    {"id": 2, "name": "Bob", "subType": "Priest"},
]


def test_spaced_class_name_inserts_space_before_capitals() -> None:
    assert spaced_class_name("DeathKnight") == "Death Knight"
    assert spaced_class_name("DemonHunter") == "Demon Hunter"


def test_spaced_class_name_handles_none() -> None:
    assert spaced_class_name(None) is None


def test_build_actor_lookup() -> None:
    lookup = build_actor_lookup(ACTORS)
    assert lookup[1] == {"name": "Alice", "class": "Death Knight"}
    assert lookup[2] == {"name": "Bob", "class": "Priest"}


def test_actors_from_player_details_dict_shape() -> None:
    details = {
        "tanks": [{"id": 1, "name": "Alice", "type": "DeathKnight"}],
        "healers": [{"id": 2, "name": "Bob", "type": "Priest"}],
    }
    actors = actors_from_player_details(details)
    assert {"id": 1, "name": "Alice", "subType": "DeathKnight"} in actors
    assert {"id": 2, "name": "Bob", "subType": "Priest"} in actors


def test_actors_from_player_details_empty_list_for_filler_fight() -> None:
    assert actors_from_player_details([]) == []


def test_distinct_ability_names_dedupes_and_sorts() -> None:
    events = [
        {"ability_name": "Zap", "abilityGameID": 2, "ability_icon": "zap.jpg"},
        {"ability_name": "Ammo", "abilityGameID": 1, "ability_icon": "ammo.jpg"},
        {"ability_name": "Zap", "abilityGameID": 2, "ability_icon": "zap.jpg"},
    ]
    result = distinct_ability_names(events)
    assert [a["name"] for a in result] == ["Ammo", "Zap"]


def test_avoidable_damage_hits_filters_by_ability_id() -> None:
    actor_lookup = build_actor_lookup(ACTORS)
    damage_taken = [
        {
            "targetID": 1,
            "abilityGameID": 100,
            "ability_name": "Bad Puddle",
            "ability_icon": "puddle.jpg",
            "amount": 5000,
            "hitPoints": 5000,
            "maxHitPoints": 10000,
            "timestamp": 1000,
        },
        {
            "targetID": 1,
            "abilityGameID": 200,
            "ability_name": "Normal Hit",
            "timestamp": 2000,
        },
    ]
    hits = avoidable_damage_hits(damage_taken, actor_lookup, {100})
    assert len(hits) == 1
    assert hits[0]["ability"] == "Bad Puddle"
    assert hits[0]["player"] == "Alice"
    assert hits[0]["hp_pct_after"] == 50


def test_avoidable_damage_hits_empty_when_no_avoidable_ids() -> None:
    actor_lookup = build_actor_lookup(ACTORS)
    damage_taken = [{"targetID": 1, "abilityGameID": 100, "timestamp": 1000}]
    assert avoidable_damage_hits(damage_taken, actor_lookup, set()) == []


def _crystal_hit(target_id: int, ts: int, ability: str = "Heaven's Glaives") -> dict:
    return {
        "targetID": target_id,
        "abilityGameID": 1,
        "ability_name": ability,
        "timestamp": ts,
    }


def _crystal_debuff(target_id: int, applied: int, removed: int | None) -> list[dict]:
    events = [
        {
            "targetID": target_id,
            "type": "applydebuff",
            "ability_name": "Glimmering",
            "timestamp": applied,
        }
    ]
    if removed is not None:
        events.append(
            {
                "targetID": target_id,
                "type": "removedebuff",
                "ability_name": "Glimmering",
                "timestamp": removed,
            }
        )
    return events


def test_dawn_crystal_violations_requires_debuff_active() -> None:
    actor_lookup = build_actor_lookup(ACTORS)
    hits = [_crystal_hit(1, 5000)]
    # No debuff at all -> not holding a crystal -> no violation.
    assert dawn_crystal_violations(hits, [], actor_lookup) == []

    debuffs = _crystal_debuff(1, applied=6000, removed=None)  # applied after the hit
    assert dawn_crystal_violations(hits, debuffs, actor_lookup) == []


def test_dawn_crystal_violations_flags_hit_while_holding_crystal() -> None:
    actor_lookup = build_actor_lookup(ACTORS)
    hits = [_crystal_hit(1, 5000)]
    debuffs = _crystal_debuff(1, applied=1000, removed=10000)
    violations = dawn_crystal_violations(hits, debuffs, actor_lookup)
    assert len(violations) == 1
    assert violations[0]["player"] == "Alice"
    assert violations[0]["ability"] == "Heaven's Glaives"


def test_dawn_crystal_violations_merges_cluster_within_window() -> None:
    actor_lookup = build_actor_lookup(ACTORS)
    hits = [_crystal_hit(1, 1000), _crystal_hit(1, 1500), _crystal_hit(1, 2000)]
    debuffs = _crystal_debuff(1, applied=0, removed=None)
    violations = dawn_crystal_violations(hits, debuffs, actor_lookup)
    assert len(violations) == 1
    assert violations[0]["timestamp_ms"] == 1000


def test_dawn_crystal_violations_splits_cluster_beyond_window() -> None:
    actor_lookup = build_actor_lookup(ACTORS)
    hits = [
        _crystal_hit(1, 1000),
        _crystal_hit(1, 5000),
    ]  # 4s apart, over the 2s window
    debuffs = _crystal_debuff(1, applied=0, removed=None)
    violations = dawn_crystal_violations(hits, debuffs, actor_lookup)
    assert len(violations) == 2


def test_death_usage_entries_shape() -> None:
    deaths = [{"targetID": 1, "timestamp": 5000}]
    entries = death_usage_entries(ACTORS, deaths)
    assert entries == [
        {
            "player": "Alice",
            "class": "Death Knight",
            "name": "Death",
            "kind": "death",
            "ability_id": None,
            "icon": None,
            "timestamp_ms": 5000,
        }
    ]


def test_death_usage_entries_skips_unknown_actor() -> None:
    deaths = [{"targetID": 999, "timestamp": 5000}]
    assert death_usage_entries(ACTORS, deaths) == []


TRACKED_ABILITIES = [
    {
        "name": "Icebound Fortitude",
        "wow_class": "Death Knight",
        "kind": "defensive",
        "cooldown_seconds": 180,
        "ability_id": 48792,
        "icon": "spell_icon.jpg",
    },
    {
        "name": "Power Word: Shield",
        "wow_class": "Priest",
        "kind": "external",
        "cooldown_seconds": 8,
        "ability_id": 17,
        "icon": "pws.jpg",
    },
]


def test_fight_ability_usage_filters_by_allowed_kinds() -> None:
    casts = [
        {
            "sourceID": 1,
            "abilityGameID": 48792,
            "ability_name": "Icebound Fortitude",
            "timestamp": 1000,
        },
        {
            "sourceID": 2,
            "targetID": 1,
            "abilityGameID": 17,
            "ability_name": "Power Word: Shield",
            "timestamp": 2000,
        },
    ]
    usage = fight_ability_usage(ACTORS, casts, TRACKED_ABILITIES, {"defensive"})
    assert len(usage) == 1
    assert usage[0]["name"] == "Icebound Fortitude"


def test_fight_ability_usage_includes_target_for_external_kind() -> None:
    casts = [
        {
            "sourceID": 2,
            "targetID": 1,
            "abilityGameID": 17,
            "ability_name": "Power Word: Shield",
            "timestamp": 2000,
        },
    ]
    usage = fight_ability_usage(ACTORS, casts, TRACKED_ABILITIES, {"external"})
    assert usage[0]["target"] == "Alice"
    assert usage[0]["target_class"] == "Death Knight"


def test_fight_ability_usage_skips_fake_channel_tick_events() -> None:
    casts = [
        {
            "sourceID": 1,
            "abilityGameID": 48792,
            "ability_name": "Icebound Fortitude",
            "timestamp": 1000,
            "fake": True,
        },
    ]
    usage = fight_ability_usage(ACTORS, casts, TRACKED_ABILITIES, {"defensive"})
    assert usage == []


def test_fight_ability_usage_includes_deaths_when_passed() -> None:
    usage = fight_ability_usage(
        ACTORS,
        [],
        TRACKED_ABILITIES,
        {"defensive"},
        deaths=[{"targetID": 1, "timestamp": 500}],
    )
    assert len(usage) == 1
    assert usage[0]["kind"] == "death"


def test_build_debuff_intervals_by_id_and_active_debuffs_at() -> None:
    debuffs = [
        {"targetID": 1, "abilityGameID": 42, "type": "applydebuff", "timestamp": 1000},
        {"targetID": 1, "abilityGameID": 42, "type": "removedebuff", "timestamp": 5000},
    ]
    intervals = build_debuff_intervals_by_id(debuffs)
    flagged = [{"ability_id": 42, "name": "Heal Absorb", "icon": "icon.jpg"}]

    assert active_debuffs_at(intervals, 1, 3000, flagged) == [
        {"name": "Heal Absorb", "ability_id": 42, "icon": "icon.jpg"}
    ]
    assert active_debuffs_at(intervals, 1, 6000, flagged) == []
    assert active_debuffs_at(intervals, 1, 3000, []) == []


def test_build_hp_samples_by_actor_and_nearest_lookup_via_analyze_fight() -> None:
    samples = build_hp_samples_by_actor(
        [{"targetID": 1, "timestamp": 1000, "hitPoints": 50, "maxHitPoints": 100}]
    )
    assert samples[1] == ((1000,), (50,))


def test_analyze_fight_records_death_with_heal_and_cooldown_status() -> None:
    death_ts = 10_000
    deaths = [
        {
            "targetID": 1,
            "timestamp": death_ts,
            "killing_ability_name": "Big Hit",
            "killingAbilityGameID": 100,
            "killing_ability_icon": "bighit.jpg",
        }
    ]
    damage_taken = [
        {
            "sourceID": None,
            "targetID": 1,
            "abilityGameID": 100,
            "ability_name": "Big Hit",
            "ability_icon": "bighit.jpg",
            "amount": 9000,
            "hitPoints": 0,
            "maxHitPoints": 10000,
            "timestamp": death_ts,
        }
    ]
    healing = [
        {
            "sourceID": 2,
            "targetID": 1,
            "type": "heal",
            "abilityGameID": 17,
            "ability_name": "Flash Heal",
            "amount": 500,
            "hitPoints": 1000,
            "maxHitPoints": 10000,
            "timestamp": death_ts - 2000,
        }
    ]
    # Icebound Fortitude was used 60s before death, well within its 180s cooldown -> unavailable.
    casts = [
        {
            "sourceID": 1,
            "abilityGameID": 48792,
            "ability_name": "Icebound Fortitude",
            "timestamp": death_ts - 60_000,
        }
    ]
    result = analyze_fight(
        ACTORS,
        deaths,
        damage_taken,
        casts,
        buffs=[],
        healing=healing,
        tracked_abilities=TRACKED_ABILITIES,
    )
    assert len(result["deaths"]) == 1
    death_entry = result["deaths"][0]
    assert death_entry["player"] == "Alice"
    assert death_entry["killing_ability"] == "Big Hit"

    cooldowns = {c["name"]: c for c in death_entry["cooldown_status"]}
    assert cooldowns["Icebound Fortitude"]["available"] is False

    heal_groups = [e for e in death_entry["timeline"] if e["kind"] == "heal_group"]
    assert len(heal_groups) == 1
    assert heal_groups[0]["heals"][0]["label"] == "Flash Heal"


def test_analyze_fight_cooldown_available_when_never_cast() -> None:
    deaths = [
        {
            "targetID": 1,
            "timestamp": 10_000,
            "killing_ability_name": "Big Hit",
            "killingAbilityGameID": 100,
        }
    ]
    result = analyze_fight(
        ACTORS,
        deaths,
        damage_taken=[],
        casts=[],
        buffs=[],
        tracked_abilities=TRACKED_ABILITIES,
    )
    cooldowns = {c["name"]: c for c in result["deaths"][0]["cooldown_status"]}
    assert cooldowns["Icebound Fortitude"]["available"] is True
    assert cooldowns["Icebound Fortitude"]["seconds_since_use"] is None


def test_analyze_fight_skips_death_for_unknown_actor() -> None:
    deaths = [{"targetID": 999, "timestamp": 10_000, "killing_ability_name": "Big Hit"}]
    result = analyze_fight(ACTORS, deaths, damage_taken=[], casts=[], buffs=[])
    assert result["deaths"] == []


def test_analyze_fight_raid_cooldown_and_potion_usage() -> None:
    tracked = TRACKED_ABILITIES + [
        {
            "name": "Aura Mastery",
            "wow_class": "Paladin",
            "kind": "raid",
            "cooldown_seconds": 180,
            "ability_id": 31821,
            "icon": "aura.jpg",
        },
        {
            "name": "Healthstone",
            "wow_class": None,
            "kind": "healthstone",
            "cooldown_seconds": None,
            "ability_id": 5512,
            "icon": "hs.jpg",
        },
    ]
    actors = ACTORS + [{"id": 3, "name": "Carol", "subType": "Paladin"}]
    casts = [
        {
            "sourceID": 3,
            "abilityGameID": 31821,
            "ability_name": "Aura Mastery",
            "timestamp": 1000,
        },
        {
            "sourceID": 1,
            "abilityGameID": 5512,
            "ability_name": "Healthstone",
            "timestamp": 2000,
        },
    ]
    result = analyze_fight(
        actors,
        deaths=[],
        damage_taken=[],
        casts=casts,
        buffs=[],
        tracked_abilities=tracked,
    )
    assert len(result["raid_cooldown_usage"]) == 1
    assert result["raid_cooldown_usage"][0]["player"] == "Carol"
    assert len(result["potion_usage"]) == 1
    assert result["potion_usage"][0]["kind"] == "healthstone"
