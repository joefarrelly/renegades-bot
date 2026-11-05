from bot.wcl_analysis import (
    active_debuffs_at,
    actors_from_player_details,
    analyze_fight,
    avoidable_damage_hits,
    boss_ability_usage_entries,
    boss_cast_usage_entries,
    build_actor_lookup,
    build_debuff_intervals_by_id,
    build_hp_samples_by_actor,
    ORB_WAVE_MIN_SOAKS,
    caustic_globule_set_stack_histories,
    caustic_globule_soak_counts,
    caustic_globule_soak_waves,
    coiled_altar_deathguard_deaths,
    coiled_altar_ghost_collision_deaths,
    coiled_altar_ghost_collisions,
    coiled_altar_ghost_movers,
    coiled_altar_gravebound_deaths,
    coiled_altar_mind_control_deaths,
    coiled_altar_soak_death_context,
    coiled_altar_soak_participation,
    coiled_altar_soak_sequences,
    coiled_altar_unnerving_fixation_violations,
    coiled_altar_wail_of_terror_interrupts,
    dawn_crystal_violations,
    death_usage_entries,
    distinct_ability_names,
    distinct_death_only_ability_names,
    entombed_sentinels_big_soaks,
    entombed_sentinels_green_circle_soaks,
    entombed_sentinels_helical_toxins_collisions,
    entombed_sentinels_helical_toxins_numbers,
    entombed_sentinels_mark_extensions,
    entombed_sentinels_mark_stack_caps,
    entombed_sentinels_mark_violations,
    entombed_sentinels_protovenom_eruptions,
    entombed_sentinels_shifting_protovenom_pairs,
    entombed_sentinels_sides,
    eternal_venom_orb_explosions,
    eternal_venom_stack_cap_deaths_context,
    eternal_venom_stack_causes,
    eternal_venom_violations,
    fight_ability_usage,
    grasping_fangs_timeline,
    group_soak_death_context,
    group_soak_sequences,
    player_actor_ids,
    serpents_bite_soaks,
    spaced_class_name,
    spectral_coils_soak_pairs,
    broodling_position_events,
    twin_fangs_broodling_waves,
    twin_fangs_font_soaks,
    ulatek_caustic_waves_hits,
    ulatek_egg_outside_pickups,
    ulatek_egg_pickups,
    ulatek_egg_violations,
    ulatek_team_assignment,
    ulatek_venomous_heart_casts,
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


def test_distinct_ability_names_excludes_self_sourced_when_requested() -> None:
    events = [
        {
            "ability_name": "Burning Rush",
            "abilityGameID": 1,
            "sourceID": 1,
            "targetID": 1,
        },
        {
            "ability_name": "Bad Puddle",
            "abilityGameID": 2,
            "sourceID": 99,
            "targetID": 1,
        },
    ]
    result = distinct_ability_names(events, exclude_self_sourced=True)
    assert [a["name"] for a in result] == ["Bad Puddle"]
    # Without the flag, self-sourced abilities are still included (e.g. debuffs, already
    # restricted to NPC-sourced entries upstream so this doesn't matter there).
    assert [a["name"] for a in distinct_ability_names(events)] == [
        "Bad Puddle",
        "Burning Rush",
    ]


def test_distinct_ability_names_excludes_hardcoded_self_inflicted_ids() -> None:
    events = [
        {
            "ability_name": "Shadow Word: Death",
            "abilityGameID": 32409,
            "sourceID": -1,
            "targetID": 1,
        },
        {
            # A real, unattributed boss ground-effect mechanic also comes through as
            # sourceID -1: source alone can't distinguish it from self-inflicted damage, so it
            # must stay unless its own ability id is hardcoded, which it isn't here.
            "ability_name": "Abyssal Pool",
            "abilityGameID": 3,
            "sourceID": -1,
            "targetID": 1,
        },
    ]
    result = distinct_ability_names(events, exclude_self_sourced=True)
    assert [a["name"] for a in result] == ["Abyssal Pool"]


def test_distinct_ability_names_allowed_source_ids_drops_non_npc_sources() -> None:
    # e.g. Coiled Altar's Mind Control briefly makes a player (id 1) hostile: their normal
    # spec ability shouldn't surface as an avoidable-damage candidate alongside the boss's own
    # ability (sourced from NPC id 99).
    events = [
        {"ability_name": "Frostbolt", "abilityGameID": 1, "sourceID": 1, "targetID": 2},
        {
            "ability_name": "Bad Puddle",
            "abilityGameID": 2,
            "sourceID": 99,
            "targetID": 2,
        },
    ]
    result = distinct_ability_names(events, allowed_source_ids={99, -1})
    assert [a["name"] for a in result] == ["Bad Puddle"]


def test_distinct_ability_names_exclude_source_ids_drops_roster_players() -> None:
    events = [
        {"ability_name": "Frostbolt", "abilityGameID": 1, "sourceID": 1, "targetID": 2},
        {
            "ability_name": "Bad Puddle",
            "abilityGameID": 2,
            "sourceID": 99,
            "targetID": 2,
        },
    ]
    result = distinct_ability_names(events, exclude_source_ids={1, 2})
    assert [a["name"] for a in result] == ["Bad Puddle"]


def test_player_actor_ids_collects_ids_across_roles() -> None:
    details = {
        "tanks": [{"id": 1, "name": "Alice"}],
        "healers": [{"id": 2, "name": "Bob"}],
        "dps": [{"id": 3, "name": "Carol"}],
    }
    assert player_actor_ids(details) == {1, 2, 3}


def test_player_actor_ids_empty_list_for_filler_fight() -> None:
    assert player_actor_ids([]) == set()


def test_distinct_death_only_ability_names_excludes_names_seen_as_damage() -> None:
    deaths = [
        {
            "killing_ability_name": "Instant Kill Beam",
            "killingAbilityGameID": 300,
            "killing_ability_icon": "beam.jpg",
        },
        {
            "killing_ability_name": "Bad Puddle",
            "killingAbilityGameID": 100,
            "killing_ability_icon": "puddle.jpg",
        },
        {"killing_ability_name": None, "killingAbilityGameID": None},
    ]
    damage_taken = [{"ability_name": "Bad Puddle", "abilityGameID": 100}]
    result = distinct_death_only_ability_names(deaths, damage_taken)
    assert [a["name"] for a in result] == ["Instant Kill Beam"]
    assert result[0]["ability_id"] == 300
    assert result[0]["icon"] == "beam.jpg"


def test_death_only_ability_names_keeps_self_sourced_damage_excluded() -> None:
    # Shadow Word: Death still generated a real (self-sourced) DamageTaken event, so it isn't
    # "death-only" even though it's filtered out of the avoidable-damage candidate list.
    deaths = [
        {
            "killing_ability_name": "Shadow Word: Death",
            "killingAbilityGameID": 400,
            "killing_ability_icon": "swd.jpg",
        }
    ]
    damage_taken = [
        {
            "ability_name": "Shadow Word: Death",
            "abilityGameID": 400,
            "sourceID": 1,
            "targetID": 1,
        }
    ]
    assert distinct_death_only_ability_names(deaths, damage_taken) == []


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
    hits = avoidable_damage_hits(damage_taken, [], actor_lookup, {100})
    assert len(hits) == 1
    assert hits[0]["ability"] == "Bad Puddle"
    assert hits[0]["player"] == "Alice"
    assert hits[0]["hp_pct_after"] == 50


def test_avoidable_damage_hits_empty_when_no_avoidable_ids() -> None:
    actor_lookup = build_actor_lookup(ACTORS)
    damage_taken = [{"targetID": 1, "abilityGameID": 100, "timestamp": 1000}]
    assert avoidable_damage_hits(damage_taken, [], actor_lookup, set()) == []


def test_avoidable_damage_hits_collapses_ticks_within_one_debuff_span() -> None:
    """A standing-in-it ground effect (same ability_id as damage and debuff) that ticks
    repeatedly while held should show as one hit, not one per tick."""
    actor_lookup = build_actor_lookup(ACTORS)
    damage_taken = [
        {
            "targetID": 1,
            "abilityGameID": 100,
            "ability_name": "Caustic Waves",
            "ability_icon": "waves.jpg",
            "amount": 1000,
            "hitPoints": 9000,
            "maxHitPoints": 10000,
            "timestamp": 1000,
        },
        {
            "targetID": 1,
            "abilityGameID": 100,
            "ability_name": "Caustic Waves",
            "ability_icon": "waves.jpg",
            "amount": 1000,
            "hitPoints": 8000,
            "maxHitPoints": 10000,
            "timestamp": 3000,
        },
    ]
    debuffs = [
        {"targetID": 1, "abilityGameID": 100, "type": "applydebuff", "timestamp": 900},
        {
            "targetID": 1,
            "abilityGameID": 100,
            "type": "removedebuff",
            "timestamp": 4000,
        },
    ]
    hits = avoidable_damage_hits(damage_taken, debuffs, actor_lookup, {100})
    assert len(hits) == 1
    assert hits[0]["amount"] == 2000
    assert hits[0]["timestamp_ms"] == 1000
    assert hits[0]["hp_pct_after"] == 80


def test_avoidable_damage_hits_reapplied_debuff_is_a_new_hit() -> None:
    actor_lookup = build_actor_lookup(ACTORS)
    damage_taken = [
        {
            "targetID": 1,
            "abilityGameID": 100,
            "ability_name": "Caustic Waves",
            "amount": 1000,
            "timestamp": 1000,
        },
        {
            "targetID": 1,
            "abilityGameID": 100,
            "ability_name": "Caustic Waves",
            "amount": 1000,
            "timestamp": 5000,
        },
    ]
    debuffs = [
        {"targetID": 1, "abilityGameID": 100, "type": "applydebuff", "timestamp": 900},
        {
            "targetID": 1,
            "abilityGameID": 100,
            "type": "removedebuff",
            "timestamp": 2000,
        },
        {"targetID": 1, "abilityGameID": 100, "type": "applydebuff", "timestamp": 4900},
        {
            "targetID": 1,
            "abilityGameID": 100,
            "type": "removedebuff",
            "timestamp": 6000,
        },
    ]
    hits = avoidable_damage_hits(damage_taken, debuffs, actor_lookup, {100})
    assert len(hits) == 2


def test_boss_ability_usage_entries_avoidable_damage_uses_flagged_name_and_icon() -> (
    None
):
    damage_taken = [
        {
            "targetID": 1,
            "abilityGameID": 100,
            "ability_name": "Bad Puddle (WCL name)",
            "ability_icon": "wcl-icon.jpg",
            "amount": 5000,
            "timestamp": 1000,
        }
    ]
    flagged = [
        {
            "name": "Bad Puddle",
            "kind": "avoidable_damage",
            "ability_id": 100,
            "icon": "puddle.jpg",
        }
    ]
    entries = boss_ability_usage_entries(ACTORS, damage_taken, [], flagged)
    assert entries == [
        {
            "player": "Alice",
            "class": "Death Knight",
            "name": "Bad Puddle",
            "kind": "avoidable_damage",
            "ability_id": 100,
            "icon": "puddle.jpg",
            "timestamp_ms": 1000,
            "target": None,
            "target_class": None,
        }
    ]


def test_boss_ability_usage_entries_heal_absorb_marks_debuff_apply() -> None:
    debuffs = [
        {"targetID": 2, "abilityGameID": 200, "type": "applydebuff", "timestamp": 500},
        {
            "targetID": 2,
            "abilityGameID": 200,
            "type": "removedebuff",
            "timestamp": 1500,
        },
    ]
    flagged = [
        {
            "name": "Shroud",
            "kind": "heal_absorb",
            "ability_id": 200,
            "icon": "shroud.jpg",
        }
    ]
    entries = boss_ability_usage_entries(ACTORS, [], debuffs, flagged)
    assert entries == [
        {
            "player": "Bob",
            "class": "Priest",
            "name": "Shroud",
            "kind": "heal_absorb",
            "ability_id": 200,
            "icon": "shroud.jpg",
            "timestamp_ms": 500,
            "target": None,
            "target_class": None,
        }
    ]


def test_boss_ability_usage_entries_empty_when_no_flagged_abilities() -> None:
    assert boss_ability_usage_entries(ACTORS, [{"targetID": 1}], [], []) == []


def test_boss_cast_usage_entries_filters_to_cast_type_only() -> None:
    boss_casts = [
        {
            "type": "begincast",
            "sourceID": 6,
            "source_name": "The Twin Fangs",
            "abilityGameID": 900,
            "ability_name": "Eternal Venom",
            "ability_icon": "venom.jpg",
            "timestamp": 500,
        },
        {
            "type": "cast",
            "sourceID": 6,
            "source_name": "The Twin Fangs",
            "abilityGameID": 900,
            "ability_name": "Eternal Venom",
            "ability_icon": "venom.jpg",
            "timestamp": 1000,
        },
    ]
    entries = boss_cast_usage_entries(boss_casts)
    assert entries == [
        {
            "player": "The Twin Fangs",
            "class": None,
            "name": "Eternal Venom",
            "kind": "boss_cast",
            "ability_id": 900,
            "icon": "venom.jpg",
            "timestamp_ms": 1000,
            "target": None,
            "target_class": None,
        }
    ]


def test_boss_cast_usage_entries_falls_back_to_boss_when_source_name_missing() -> None:
    boss_casts = [
        {
            "type": "cast",
            "sourceID": 99,
            "source_name": None,
            "abilityGameID": 1,
            "ability_name": "Unknown Cast",
            "timestamp": 200,
        }
    ]
    entries = boss_cast_usage_entries(boss_casts)
    assert entries[0]["player"] == "Boss"


def test_boss_cast_usage_entries_empty_for_no_casts() -> None:
    assert boss_cast_usage_entries([]) == []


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


def _egg_hit(target_id: int, ts: int, ability: str = "Caustic Waves") -> dict:
    return {
        "targetID": target_id,
        "abilityGameID": 2,
        "ability_name": ability,
        "timestamp": ts,
    }


def _egg_debuff(target_id: int, applied: int, removed: int | None) -> list[dict]:
    events = [
        {
            "targetID": target_id,
            "type": "applydebuff",
            "ability_name": "Malignant Shell",
            "timestamp": applied,
        }
    ]
    if removed is not None:
        events.append(
            {
                "targetID": target_id,
                "type": "removedebuff",
                "ability_name": "Malignant Shell",
                "timestamp": removed,
            }
        )
    return events


def _egg_death(target_id: int, ts: int, ability: str = "Melee") -> dict:
    return {
        "targetID": target_id,
        "timestamp": ts,
        "killingAbilityGameID": 1,
        "killing_ability_name": ability,
        "killing_ability_icon": "icon.jpg",
    }


def _egg_tick(target_id: int, ts: int) -> dict:
    # Malignant Shell also deals its own periodic self-damage while held: the signal
    # ulatek_egg_violations uses to corroborate an open (unclosed) interval, see
    # ULATEK_EGG_TICK_CORROBORATION_WINDOW_MS.
    return {
        "targetID": target_id,
        "abilityGameID": 3,
        "ability_name": "Malignant Shell",
        "timestamp": ts,
    }


def test_ulatek_egg_violations_requires_debuff_active() -> None:
    actor_lookup = build_actor_lookup(ACTORS)
    hits = [_egg_hit(1, 5000)]
    # No debuff at all -> not holding an egg -> no violation.
    assert ulatek_egg_violations(hits, [], [], actor_lookup) == []

    debuffs = _egg_debuff(1, applied=6000, removed=None)  # applied after the hit
    assert ulatek_egg_violations(hits, debuffs, [], actor_lookup) == []


def test_ulatek_egg_violations_flags_hit_while_holding_egg() -> None:
    actor_lookup = build_actor_lookup(ACTORS)
    hits = [_egg_hit(1, 5000)]
    debuffs = _egg_debuff(1, applied=1000, removed=10000)
    violations = ulatek_egg_violations(hits, debuffs, [], actor_lookup)
    assert len(violations) == 1
    assert violations[0]["player"] == "Alice"
    assert violations[0]["ability"] == "Caustic Waves"
    assert violations[0]["died"] is False


def test_ulatek_egg_violations_flags_hit_that_triggers_removal() -> None:
    actor_lookup = build_actor_lookup(ACTORS)
    # The hit itself pops the egg: WCL can log the removedebuff a few ms before the triggering
    # damage event, not strictly after it.
    hits = [_egg_hit(1, 5024)]
    debuffs = _egg_debuff(1, applied=1000, removed=5000)
    violations = ulatek_egg_violations(hits, debuffs, [], actor_lookup)
    assert len(violations) == 1
    assert violations[0]["timestamp_ms"] == 5024


def test_ulatek_egg_violations_flags_death_while_holding_egg() -> None:
    actor_lookup = build_actor_lookup(ACTORS)
    debuffs = _egg_debuff(1, applied=1000, removed=None)
    # A real holder's last self-damage tick lands within about a tick cadence of their death.
    damage_taken = [_egg_tick(1, 4000), _egg_tick(1, 4900)]
    deaths = [_egg_death(1, 5031)]
    violations = ulatek_egg_violations(damage_taken, debuffs, deaths, actor_lookup)
    assert len(violations) == 1
    assert violations[0]["player"] == "Alice"
    assert violations[0]["ability"] == "Melee"
    assert violations[0]["died"] is True


def test_ulatek_egg_violations_ignores_death_with_no_ticks() -> None:
    actor_lookup = build_actor_lookup(ACTORS)
    debuffs = _egg_debuff(1, applied=1000, removed=None)
    deaths = [_egg_death(1, 5000)]
    # Never actually ticked (e.g. died before the debuff was ever a real hold) -> no violation.
    assert ulatek_egg_violations([], debuffs, deaths, actor_lookup) == []


def test_ulatek_egg_violations_ignores_death_long_after_last_tick() -> None:
    actor_lookup = build_actor_lookup(ACTORS)
    debuffs = _egg_debuff(1, applied=1000, removed=None)
    # Ticks stop well before death (e.g. the egg was deposited, but WCL never logged the
    # removedebuff before a wipe ended the pull) -> not a violation, see
    # ULATEK_EGG_TICK_CORROBORATION_WINDOW_MS's own comment for the real wipe this mirrors.
    damage_taken = [_egg_tick(1, 4000), _egg_tick(1, 5000)]
    deaths = [_egg_death(1, 30000)]
    assert ulatek_egg_violations(damage_taken, debuffs, deaths, actor_lookup) == []


def test_ulatek_egg_violations_merges_cluster_within_window() -> None:
    actor_lookup = build_actor_lookup(ACTORS)
    hits = [_egg_hit(1, 1000), _egg_hit(1, 1500), _egg_hit(1, 2000)]
    debuffs = _egg_debuff(1, applied=0, removed=10000)
    violations = ulatek_egg_violations(hits, debuffs, [], actor_lookup)
    assert len(violations) == 1
    assert violations[0]["timestamp_ms"] == 1000


def test_ulatek_egg_violations_splits_cluster_beyond_window() -> None:
    actor_lookup = build_actor_lookup(ACTORS)
    hits = [
        _egg_hit(1, 1000),
        _egg_hit(1, 5000),
    ]  # 4s apart, over the 2s window
    debuffs = _egg_debuff(1, applied=0, removed=10000)
    violations = ulatek_egg_violations(hits, debuffs, [], actor_lookup)
    assert len(violations) == 2


CAUSTIC_WAVES_ROSTER = [
    {"id": 1, "name": "Alice", "class": "Death Knight"},
    {"id": 2, "name": "Bob", "class": "Priest"},
    {"id": 3, "name": "Carol", "class": "Rogue"},
]


def test_ulatek_caustic_waves_hits_empty_without_hits() -> None:
    actor_lookup = build_actor_lookup(ACTORS)
    # No hits at all -> section is hidden entirely, not a roster of green zeros.
    assert ulatek_caustic_waves_hits([], actor_lookup, CAUSTIC_WAVES_ROSTER) == []
    other = [_egg_hit(1, 1000, ability="Mephitic Thrash")]
    assert ulatek_caustic_waves_hits(other, actor_lookup, CAUSTIC_WAVES_ROSTER) == []


def test_ulatek_caustic_waves_hits_counts_regardless_of_egg() -> None:
    actor_lookup = build_actor_lookup(ACTORS)
    # No Malignant Shell debuff anywhere: still counted, unlike ulatek_egg_violations.
    # Carol is on the roster but never hit -> count 0, sorted last.
    hits = [_egg_hit(1, 1000), _egg_hit(2, 2000), _egg_hit(2, 20000)]
    rows = ulatek_caustic_waves_hits(hits, actor_lookup, CAUSTIC_WAVES_ROSTER)
    assert rows == [
        {"player": "Bob", "class": "Priest", "count": 2},
        {"player": "Alice", "class": "Death Knight", "count": 1},
        {"player": "Carol", "class": "Rogue", "count": 0},
    ]


def test_ulatek_caustic_waves_hits_clusters_continuous_standin() -> None:
    actor_lookup = build_actor_lookup(ACTORS)
    # 1000/1500/2000 are one continuous stand-in (<=2s apart); 5000 is a fresh hit.
    hits = [_egg_hit(1, 1000), _egg_hit(1, 1500), _egg_hit(1, 2000), _egg_hit(1, 5000)]
    rows = ulatek_caustic_waves_hits(hits, actor_lookup, CAUSTIC_WAVES_ROSTER)
    assert rows == [
        {"player": "Alice", "class": "Death Knight", "count": 2},
        {"player": "Bob", "class": "Priest", "count": 0},
        {"player": "Carol", "class": "Rogue", "count": 0},
    ]


def test_ulatek_caustic_waves_hits_skips_unknown_actor() -> None:
    actor_lookup = build_actor_lookup(ACTORS)
    hits = [_egg_hit(1, 1000), _egg_hit(999, 1000)]
    rows = ulatek_caustic_waves_hits(hits, actor_lookup, CAUSTIC_WAVES_ROSTER)
    assert rows == [
        {"player": "Alice", "class": "Death Knight", "count": 1},
        {"player": "Bob", "class": "Priest", "count": 0},
        {"player": "Carol", "class": "Rogue", "count": 0},
    ]


HEART_ACTOR_ID = 900
BOSS_ACTOR_ID = 800
OTHER_ADD_ID = 700


def _heart_boss_casts(*anchor_ts: int) -> list[dict]:
    events = []
    for ts in anchor_ts:
        events.append(
            {
                "abilityGameID": 1286860,
                "type": "cast",
                "timestamp": ts - 40,
                "sourceID": BOSS_ACTOR_ID,
            }
        )
        events.append(
            {
                "abilityGameID": 1299526,
                "type": "cast",
                "timestamp": ts,
                "sourceID": HEART_ACTOR_ID,
            }
        )
    return events


def _pcast(
    source_id: int, target_id: int, ts: int, name: str = "Nuke", ctype: str = "cast"
) -> dict:
    return {
        "type": ctype,
        "timestamp": ts,
        "sourceID": source_id,
        "targetID": target_id,
        "abilityGameID": 111,
        "ability_name": name,
        "ability_icon": "icon.jpg",
    }


def test_ulatek_venomous_heart_casts_empty_without_anchor() -> None:
    actor_lookup = build_actor_lookup(ACTORS)
    casts = [_pcast(1, HEART_ACTOR_ID, 1000)]
    assert (
        ulatek_venomous_heart_casts(casts, [], {}, actor_lookup, CAUSTIC_WAVES_ROSTER)
        == []
    )


def test_ulatek_venomous_heart_casts_buckets_by_target() -> None:
    actor_lookup = build_actor_lookup(ACTORS)
    boss_casts = _heart_boss_casts(10_000)
    casts = [
        _pcast(1, HEART_ACTOR_ID, 10_500),  # Alice: heart
        _pcast(1, HEART_ACTOR_ID, 11_000),  # Alice: heart
        _pcast(1, BOSS_ACTOR_ID, 11_500),  # Alice: body
        _pcast(2, OTHER_ADD_ID, 12_000),  # Bob: other add
        _pcast(2, 2, 12_500),  # Bob: friendly (targets Bob)
        _pcast(2, -1, 13_000),  # Bob: untargeted
        _pcast(1, HEART_ACTOR_ID, 9_000),  # before anchor -> excluded
        _pcast(1, HEART_ACTOR_ID, 31_500),  # past anchor + 21s window -> excluded
        _pcast(1, HEART_ACTOR_ID, 10_600, ctype="begincast"),  # not a cast -> excluded
        _pcast(999, HEART_ACTOR_ID, 10_700),  # non-roster source -> excluded
    ]
    burns = ulatek_venomous_heart_casts(
        casts, boss_casts, {}, actor_lookup, CAUSTIC_WAVES_ROSTER
    )
    assert len(burns) == 1
    burn = burns[0]
    assert burn["index"] == 1
    assert burn["start_ms"] == 10_000
    # anchor + ULATEK_BURN_WINDOW_MS (21s), no later burn to clamp against
    assert burn["end_ms"] == 31_000
    alice = next(p for p in burn["players"] if p["player"] == "Alice")
    bob = next(p for p in burn["players"] if p["player"] == "Bob")
    carol = next(p for p in burn["players"] if p["player"] == "Carol")
    assert (alice["heart"], alice["boss"], alice["total"]) == (2, 1, 3)
    assert (bob["other"], bob["friendly"], bob["untargeted"], bob["total"]) == (
        1,
        1,
        1,
        3,
    )
    assert carol["total"] == 0
    assert (carol["dead_before"], carol["died_at_ms"]) == (False, None)
    # sorted by heart desc, then total desc, then name
    assert [p["player"] for p in burn["players"]] == ["Alice", "Bob", "Carol"]
    assert [c["bucket"] for c in alice["casts"]] == ["heart", "heart", "boss"]


def test_ulatek_venomous_heart_casts_second_anchor_clamps_first_window() -> None:
    actor_lookup = build_actor_lookup(ACTORS)
    boss_casts = _heart_boss_casts(10_000, 25_000)
    casts = [
        _pcast(1, HEART_ACTOR_ID, 20_000),  # inside burn 1 (clamped at 25_000)
        _pcast(1, HEART_ACTOR_ID, 26_000),  # inside burn 2
    ]
    burns = ulatek_venomous_heart_casts(
        casts, boss_casts, {}, actor_lookup, CAUSTIC_WAVES_ROSTER
    )
    assert len(burns) == 2
    assert burns[0]["end_ms"] == 25_000
    assert burns[0]["players"][0]["heart"] == 1
    assert burns[1]["players"][0]["heart"] == 1


def test_ulatek_venomous_heart_casts_marks_dead_and_mid_window_deaths() -> None:
    actor_lookup = build_actor_lookup(ACTORS)
    boss_casts = _heart_boss_casts(10_000)
    casts = [_pcast(1, HEART_ACTOR_ID, 11_000)]  # Alice casts once, then dies
    deaths = {
        "Alice": {
            "player": "Alice",
            "timestamp_ms": 12_000,
        },  # mid-window, after casting
        "Bob": {"player": "Bob", "timestamp_ms": 4_000},  # dead before the burn
    }
    burns = ulatek_venomous_heart_casts(
        casts, boss_casts, deaths, actor_lookup, CAUSTIC_WAVES_ROSTER
    )
    players = {p["player"]: p for p in burns[0]["players"]}
    assert players["Alice"]["died_at_ms"] == 12_000
    assert players["Alice"]["dead_before"] is False  # cast before dying -> normal row
    assert (players["Bob"]["dead_before"], players["Bob"]["total"]) == (True, 0)
    assert players["Carol"]["dead_before"] is False  # alive, just cast nothing
    # dead-before sorts below an alive zero-cast raider
    assert [p["player"] for p in burns[0]["players"]] == ["Alice", "Carol", "Bob"]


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


VENOM_ROSTER_ACTORS = [
    {"id": 1, "name": "Alice", "subType": "DeathKnight"},
    {"id": 2, "name": "Bob", "subType": "Priest"},
    {"id": 3, "name": "Carol", "subType": "Mage"},
]


def _venom_roster():
    lookup = build_actor_lookup(VENOM_ROSTER_ACTORS)
    return [
        {"id": actor_id, "name": info["name"], "class": info["class"]}
        for actor_id, info in lookup.items()
    ]


def _venom_gain(target_id: int, timestamp: int, stack: int | None = None) -> dict:
    event = {
        "targetID": target_id,
        "abilityGameID": 1290336,
        "type": "applydebuffstack" if stack else "applydebuff",
        "timestamp": timestamp,
        "ability_name": "Eternal Venom",
        "ability_icon": "spell_nature_nullifypoison.jpg",
    }
    if stack:
        event["stack"] = stack
    return event


def _stir_event(target_id: int, timestamp: int, event_type: str) -> dict:
    return {
        "targetID": target_id,
        "abilityGameID": 1292807,
        "type": event_type,
        "timestamp": timestamp,
        "ability_name": "Stir the Depths",
        "ability_icon": "inv_ability_poison_wave.jpg",
    }


def test_eternal_venom_violations_ignores_solo_orb_soak() -> None:
    actor_lookup = build_actor_lookup(VENOM_ROSTER_ACTORS)
    roster = _venom_roster()
    debuffs = [_venom_gain(1, 5000)]
    damage_taken = [
        {"targetID": 1, "abilityGameID": 1289201, "timestamp": 5000, "sourceID": 99}
    ]
    assert (
        eternal_venom_violations(debuffs, damage_taken, [], {}, actor_lookup, roster)
        == []
    )


def test_eternal_venom_violations_flags_every_orb_explosion_hit() -> None:
    # CAUSTIC_GLOBULE_EXPLOSION_ABILITY_ID (1290338) is a distinct ability id from a deliberate
    # soak (1289201, see test_eternal_venom_violations_ignores_solo_orb_soak): every hit from it
    # is always flagged, regardless of how many players it caught -- confirmed against a real
    # ingested pull where it hit 19 of 23 players at once, not the full roster.
    actor_lookup = build_actor_lookup(VENOM_ROSTER_ACTORS)
    roster = _venom_roster()
    debuffs = [_venom_gain(1, 5000), _venom_gain(2, 5000), _venom_gain(3, 5000)]
    damage_taken = [
        {
            "targetID": tid,
            "abilityGameID": 1290338,
            "timestamp": 5000,
            "sourceID": 99,
            "ability_name": "Caustic Globule",
            "ability_icon": "orb.jpg",
        }
        for tid in (1, 2, 3)
    ]
    violations = eternal_venom_violations(
        debuffs, damage_taken, [], {}, actor_lookup, roster
    )
    assert len(violations) == 3
    assert {v["player"] for v in violations} == {"Alice", "Bob", "Carol"}
    assert all(v["kind"] == "orb_exploded" for v in violations)


def test_eternal_venom_violations_flags_orb_explosion_hitting_only_some_players() -> (
    None
):
    # Only Alice and Bob caught in the explosion, Carol untouched: still flagged for both --
    # unlike the old cluster-based detection, this doesn't require hitting everyone alive.
    actor_lookup = build_actor_lookup(VENOM_ROSTER_ACTORS)
    roster = _venom_roster()
    debuffs = [_venom_gain(1, 5000), _venom_gain(2, 5000)]
    damage_taken = [
        {"targetID": tid, "abilityGameID": 1290338, "timestamp": 5000, "sourceID": 99}
        for tid in (1, 2)
    ]
    violations = eternal_venom_violations(
        debuffs, damage_taken, [], {}, actor_lookup, roster
    )
    assert {v["player"] for v in violations} == {"Alice", "Bob"}
    assert all(v["kind"] == "orb_exploded" for v in violations)


def test_eternal_venom_violations_ignores_snake_aoe() -> None:
    actor_lookup = build_actor_lookup(VENOM_ROSTER_ACTORS)
    roster = _venom_roster()
    debuffs = [_venom_gain(1, 5000), _venom_gain(2, 5000)]
    damage_taken = [
        {"targetID": tid, "abilityGameID": 1308122, "timestamp": 5000, "sourceID": 99}
        for tid in (1, 2)
    ]
    assert (
        eternal_venom_violations(debuffs, damage_taken, [], {}, actor_lookup, roster)
        == []
    )


def test_eternal_venom_violations_ignores_correctly_targeted_corrosive_spit() -> None:
    actor_lookup = build_actor_lookup(VENOM_ROSTER_ACTORS)
    roster = _venom_roster()
    debuffs = [_venom_gain(1, 5000)]
    damage_taken = [
        {
            "targetID": 1,
            "abilityGameID": 1293295,
            "timestamp": 5000,
            "sourceID": 50,
            "sourceInstance": 1,
        }
    ]
    corrosive_spit_casts = [
        {
            "type": "cast",
            "sourceID": 50,
            "sourceInstance": 1,
            "targetID": 1,
            "timestamp": 4970,
        }
    ]
    assert (
        eternal_venom_violations(
            debuffs, damage_taken, corrosive_spit_casts, {}, actor_lookup, roster
        )
        == []
    )


def test_eternal_venom_violations_flags_untargeted_corrosive_spit() -> None:
    actor_lookup = build_actor_lookup(VENOM_ROSTER_ACTORS)
    roster = _venom_roster()
    debuffs = [_venom_gain(1, 5001), _venom_gain(2, 5000)]
    damage_taken = [
        {
            "targetID": 1,
            "abilityGameID": 1293295,
            "timestamp": 5001,
            "sourceID": 50,
            "sourceInstance": 1,
            "ability_name": "Corrosive Spit",
            "ability_icon": "spit.jpg",
        },
        {
            "targetID": 2,
            "abilityGameID": 1293295,
            "timestamp": 5000,
            "sourceID": 50,
            "sourceInstance": 1,
        },
    ]
    # The cast only targeted Bob (2); Alice (1) was caught in the AoE without being targeted.
    corrosive_spit_casts = [
        {
            "type": "cast",
            "sourceID": 50,
            "sourceInstance": 1,
            "targetID": 2,
            "timestamp": 4970,
        }
    ]
    violations = eternal_venom_violations(
        debuffs, damage_taken, corrosive_spit_casts, {}, actor_lookup, roster
    )
    assert len(violations) == 1
    assert violations[0]["player"] == "Alice"
    assert violations[0]["kind"] == "untargeted_frontal"


def test_eternal_venom_violations_flags_beam_hit_even_without_stack_gain() -> None:
    actor_lookup = build_actor_lookup(VENOM_ROSTER_ACTORS)
    roster = _venom_roster()
    # No matching stack-gain event at all (e.g. already at max stacks) -- still flagged.
    damage_taken = [
        {
            "targetID": 1,
            "abilityGameID": 1294605,
            "timestamp": 5000,
            "sourceID": 99,
            "ability_name": "Vile Flood",
            "ability_icon": "beam.jpg",
        }
    ]
    violations = eternal_venom_violations(
        [], damage_taken, [], {}, actor_lookup, roster
    )
    assert len(violations) == 1
    assert violations[0]["player"] == "Alice"
    assert violations[0]["kind"] == "beam_hit"
    assert violations[0]["timestamp_ms"] == 5000


def test_eternal_venom_violations_flags_unexplained_gain_outside_a_wave_as_unknown() -> (
    None
):
    actor_lookup = build_actor_lookup(VENOM_ROSTER_ACTORS)
    roster = _venom_roster()
    # No damage cause and no Stir the Depths span: not a wave, just unexplained.
    debuffs = [_venom_gain(1, 5000)]
    violations = eternal_venom_violations(debuffs, [], [], {}, actor_lookup, roster)
    assert len(violations) == 1
    assert violations[0]["player"] == "Alice"
    assert violations[0]["kind"] == "unknown"


def test_eternal_venom_violations_flags_orb_spawn_hit() -> None:
    actor_lookup = build_actor_lookup(VENOM_ROSTER_ACTORS)
    roster = _venom_roster()
    # Alice stood where an orb landed (Caustic Deluge) and gained a stack from it.
    debuffs = [_venom_gain(1, 5001)]
    damage_taken = [
        {
            "targetID": 1,
            "abilityGameID": 1289994,
            "timestamp": 5000,
            "ability_name": "Caustic Deluge",
            "ability_icon": "deluge.jpg",
        }
    ]
    violations = eternal_venom_violations(
        debuffs, damage_taken, [], {}, actor_lookup, roster
    )
    assert [(v["player"], v["kind"], v["gained"]) for v in violations] == [
        ("Alice", "orb_spawn", True)
    ]
    assert violations[0]["ability"] == "Caustic Deluge"


def test_eternal_venom_violations_ignores_beam_hit_the_player_was_immune_to() -> None:
    actor_lookup = build_actor_lookup(VENOM_ROSTER_ACTORS)
    roster = _venom_roster()
    # Alice (a Death Knight) is immune to the beam via Anti-Magic Shell: hitType 10, 0 damage,
    # no stack. Bob takes a normal beam hit.
    damage_taken = [
        {"targetID": 1, "abilityGameID": 1294605, "timestamp": 5000, "hitType": 10},
        {"targetID": 2, "abilityGameID": 1294605, "timestamp": 5000, "hitType": 1},
    ]
    violations = eternal_venom_violations(
        [_venom_gain(2, 5000)], damage_taken, [], {}, actor_lookup, roster
    )
    assert [(v["player"], v["kind"]) for v in violations] == [("Bob", "beam_hit")]


def test_eternal_venom_violations_single_push_is_not_rode_wave() -> None:
    actor_lookup = build_actor_lookup(VENOM_ROSTER_ACTORS)
    roster = _venom_roster()
    # One Stir the Depths span containing exactly one stack gain -- a normal single push.
    debuffs = [
        _stir_event(1, 5000, "applydebuff"),
        _venom_gain(1, 5025),
        _stir_event(1, 5300, "removedebuff"),
    ]
    violations = eternal_venom_violations(debuffs, [], [], {}, actor_lookup, roster)
    assert len(violations) == 1
    assert violations[0]["kind"] == "wave"
    assert violations[0]["rode_wave"] is False


def test_eternal_venom_violations_flags_riding_a_wave_for_two_stacks() -> None:
    actor_lookup = build_actor_lookup(VENOM_ROSTER_ACTORS)
    roster = _venom_roster()
    # Alice stays in the wave through a second push before the debuff ever falls off -- one
    # long Stir the Depths span carrying two stack gains, matching a real observed ride.
    debuffs = [
        _stir_event(1, 243252, "applydebuff"),
        _venom_gain(1, 243280),
        _venom_gain(1, 247200, stack=2),
        _stir_event(1, 248178, "removedebuff"),
        # Bob, elsewhere, takes one push -- unaffected by Alice's ride.
        _stir_event(2, 5000, "applydebuff"),
        _venom_gain(2, 5020),
        _stir_event(2, 5300, "removedebuff"),
    ]
    violations = eternal_venom_violations(debuffs, [], [], {}, actor_lookup, roster)
    alice_hits = [v for v in violations if v["player"] == "Alice"]
    bob_hits = [v for v in violations if v["player"] == "Bob"]
    assert len(alice_hits) == 2
    assert all(v["rode_wave"] is True for v in alice_hits)
    assert len(bob_hits) == 1
    assert bob_hits[0]["rode_wave"] is False


def test_eternal_venom_violations_empty_with_no_debuff_data() -> None:
    actor_lookup = build_actor_lookup(VENOM_ROSTER_ACTORS)
    roster = _venom_roster()
    # No Eternal Venom debuff data at all (any boss but Twin Fangs) -> no violations.
    assert eternal_venom_violations([], [], [], {}, actor_lookup, roster) == []


def _orb_filler_hits(target_id: int, start: int, count: int) -> list[dict]:
    """count orb-soak hits on target_id, 100ms apart from start: pads a test wave up to
    ORB_WAVE_MIN_SOAKS so it isn't dropped as a death-orb cluster. target_id should be absent
    from the roster, so the padding doesn't change any asserted player's counts.
    """
    return [
        {"targetID": target_id, "abilityGameID": 1289201, "timestamp": start + i * 100}
        for i in range(count)
    ]


def test_caustic_globule_soak_waves_groups_by_spawn_and_counts_per_player() -> None:
    actor_lookup = build_actor_lookup(VENOM_ROSTER_ACTORS)
    # Wave 1 (13064-19258, matching a real ingested pull): Alice already carries 2 stacks going
    # in and solo-soaks two orbs several seconds apart, Bob soaks one from 0 stacks -- still one
    # wave, since orbs are soaked one at a time over several seconds, not all at once. Wave 2
    # (80948, well past ORB_WAVE_GAP_MS later): Carol soaks one, already at 1 stack. Both waves
    # padded with off-roster soaks (actor 99) to a real wave's size.
    debuffs = [
        _venom_gain(1, 5000),
        _venom_gain(1, 8000, stack=2),
        _venom_gain(1, 13064, stack=3),  # Alice's orb soak #1
        _venom_gain(1, 19258, stack=4),  # Alice's orb soak #2
        _venom_gain(2, 14471),  # Bob's orb soak
        _venom_gain(3, 79000),
        _venom_gain(3, 80948, stack=2),  # Carol's orb soak
    ]
    damage_taken = [
        {"targetID": 1, "abilityGameID": 1289201, "timestamp": 13064},
        {"targetID": 2, "abilityGameID": 1289201, "timestamp": 14471},
        {"targetID": 1, "abilityGameID": 1289201, "timestamp": 19258},
        {"targetID": 3, "abilityGameID": 1289201, "timestamp": 80948},
        *_orb_filler_hits(99, 14000, ORB_WAVE_MIN_SOAKS - 3),
        *_orb_filler_hits(99, 81000, ORB_WAVE_MIN_SOAKS - 1),
    ]
    roster = _venom_roster()
    waves = caustic_globule_soak_waves(damage_taken, debuffs, {}, actor_lookup, roster)
    assert [w["number"] for w in waves] == [1, 2]
    assert waves[0]["timestamp_ms"] == 13064
    assert waves[0]["soaks"] == [
        {"player": "Alice", "class": "Death Knight", "count": 2, "stacks_before": 2},
        {"player": "Bob", "class": "Priest", "count": 1, "stacks_before": 0},
    ]
    assert waves[0]["not_soaked"] == [
        {"player": "Carol", "class": "Mage", "stacks_before": 0}
    ]
    assert waves[0]["dead"] == []
    assert waves[1]["timestamp_ms"] == 80948
    assert waves[1]["soaks"] == [
        {"player": "Carol", "class": "Mage", "count": 1, "stacks_before": 1}
    ]
    # Bob (1 stack) sorts ahead of Alice (4 stacks) despite alphabetical order -- lowest
    # stacks first, since the point is spotting who could have soaked instead.
    assert waves[1]["not_soaked"] == [
        {"player": "Bob", "class": "Priest", "stacks_before": 1},
        {"player": "Alice", "class": "Death Knight", "stacks_before": 4},
    ]
    assert waves[1]["dead"] == []


def test_caustic_globule_soak_waves_splits_dead_from_not_soaked() -> None:
    actor_lookup = build_actor_lookup(VENOM_ROSTER_ACTORS)
    roster = _venom_roster()
    # Carol died before this wave started -- her not soaking isn't a miss, so she belongs in
    # "dead", not "not_soaked".
    deaths_by_player = {"Carol": {"timestamp_ms": 10000}}
    damage_taken = [
        {"targetID": 1, "abilityGameID": 1289201, "timestamp": 13064},
        *_orb_filler_hits(99, 13100, ORB_WAVE_MIN_SOAKS - 1),
    ]
    waves = caustic_globule_soak_waves(
        damage_taken, [], deaths_by_player, actor_lookup, roster
    )
    assert waves[0]["not_soaked"] == [
        {"player": "Bob", "class": "Priest", "stacks_before": 0}
    ]
    assert waves[0]["dead"] == [{"player": "Carol", "class": "Mage"}]


def test_caustic_globule_soak_waves_drops_death_orb_clusters() -> None:
    actor_lookup = build_actor_lookup(VENOM_ROSTER_ACTORS)
    roster = _venom_roster()
    # Two real waves with a small cluster between them: the 3 orbs a dying Mythic player drops,
    # soaked 30s after wave 1 -- far enough to be its own cluster, too small to be a real wave.
    # It's dropped entirely, and the real wave after it is still numbered 2, not 3.
    damage_taken = [
        *_orb_filler_hits(99, 13000, ORB_WAVE_MIN_SOAKS),
        {"targetID": 1, "abilityGameID": 1289201, "timestamp": 43000},
        {"targetID": 2, "abilityGameID": 1289201, "timestamp": 43500},
        {"targetID": 3, "abilityGameID": 1289201, "timestamp": 44000},
        *_orb_filler_hits(99, 74000, ORB_WAVE_MIN_SOAKS),
    ]
    waves = caustic_globule_soak_waves(damage_taken, [], {}, actor_lookup, roster)
    assert [(w["number"], w["timestamp_ms"]) for w in waves] == [(1, 13000), (2, 74000)]
    assert all(w["soaks"] == [] for w in waves)


def test_caustic_globule_soak_waves_keeps_cluster_at_exactly_min_soaks() -> None:
    actor_lookup = build_actor_lookup(VENOM_ROSTER_ACTORS)
    damage_taken = _orb_filler_hits(99, 13000, ORB_WAVE_MIN_SOAKS)
    short_by_one = _orb_filler_hits(99, 13000, ORB_WAVE_MIN_SOAKS - 1)
    roster = _venom_roster()
    assert (
        len(caustic_globule_soak_waves(damage_taken, [], {}, actor_lookup, roster)) == 1
    )
    assert caustic_globule_soak_waves(short_by_one, [], {}, actor_lookup, roster) == []


def test_caustic_globule_soak_waves_empty_with_no_orb_hits() -> None:
    actor_lookup = build_actor_lookup(VENOM_ROSTER_ACTORS)
    assert caustic_globule_soak_waves([], [], {}, actor_lookup, _venom_roster()) == []


def test_caustic_globule_soak_counts_include_death_orbs_outside_any_wave() -> None:
    actor_lookup = build_actor_lookup(VENOM_ROSTER_ACTORS)
    roster = _venom_roster()
    # A real wave Alice soaks one orb in, then a 3-orb death cluster 30s later: no wave for the
    # cluster, but Alice's and Bob's soaks in it still count.
    damage_taken = [
        {"targetID": 1, "abilityGameID": 1289201, "timestamp": 13000},
        *_orb_filler_hits(99, 13100, ORB_WAVE_MIN_SOAKS - 1),
        {"targetID": 1, "abilityGameID": 1289201, "timestamp": 43000},
        {"targetID": 1, "abilityGameID": 1289201, "timestamp": 43500},
        {"targetID": 2, "abilityGameID": 1289201, "timestamp": 44000},
        # Not an orb soak -- ignored.
        {"targetID": 3, "abilityGameID": 1, "timestamp": 44000},
    ]
    waves = caustic_globule_soak_waves(damage_taken, [], {}, actor_lookup, roster)
    assert len(waves) == 1
    assert caustic_globule_soak_counts(damage_taken, actor_lookup) == {
        "Alice": 3,
        "Bob": 1,
    }


def test_eternal_venom_stack_causes_labels_expected_gains_too() -> None:
    actor_lookup = build_actor_lookup(VENOM_ROSTER_ACTORS)
    # Alice: an orb soak, a snake spawn, then a gain with no damage cause while being pushed by
    # a wave (a wave hit). Bob: a Corrosive Spit that was cast at him. Only the wave is a
    # violation, but every gain is attributed.
    debuffs = [
        _venom_gain(1, 1000),
        _venom_gain(1, 2000, stack=2),
        _stir_event(1, 2980, "applydebuff"),
        _venom_gain(1, 3000, stack=3),
        _stir_event(1, 3300, "removedebuff"),
        _venom_gain(2, 4000),
    ]
    damage_taken = [
        {"targetID": 1, "abilityGameID": 1289201, "timestamp": 1000},
        {"targetID": 1, "abilityGameID": 1308122, "timestamp": 2000},
        {
            "targetID": 2,
            "abilityGameID": 1293295,
            "timestamp": 4000,
            "sourceID": 50,
            "sourceInstance": 1,
        },
    ]
    casts = [
        {
            "type": "cast",
            "sourceID": 50,
            "sourceInstance": 1,
            "targetID": 2,
            "timestamp": 3970,
        }
    ]
    causes = eternal_venom_stack_causes(debuffs, damage_taken, casts, actor_lookup)
    assert [(c["player"], c["kind"], c["gained"]) for c in causes] == [
        ("Alice", "orb_soak", True),
        ("Alice", "snake_aoe", True),
        ("Alice", "wave", True),
        ("Bob", "targeted_frontal", True),
    ]
    violations = eternal_venom_violations(
        debuffs, damage_taken, casts, {}, actor_lookup, _venom_roster()
    )
    assert [v["kind"] for v in violations] == ["wave"]


def _venom_stack_removed(target_id: int, timestamp: int) -> dict:
    return {
        "targetID": target_id,
        "abilityGameID": 1290336,
        "type": "removedebuffstack",
        "timestamp": timestamp,
    }


def test_caustic_globule_set_stack_histories_flags_players_over_set_number_plus_one() -> (
    None
):
    actor_lookup = build_actor_lookup(VENOM_ROSTER_ACTORS)
    roster = _venom_roster()
    # Set 1 (cap 2). Alice: orb soak, snake spawn, then a wave hit mid-set -> 3, over.
    # Bob: two orb soaks -> 2, at the cap. Carol: three gains but a Group Soak took one off
    # -> 2, at the cap. A gain after the set's end doesn't count toward it.
    debuffs = [
        _venom_gain(1, 13000),
        _venom_gain(1, 13500, stack=2),
        _stir_event(1, 13980, "applydebuff"),
        _venom_gain(1, 14000, stack=3),
        _stir_event(1, 14300, "removedebuff"),
        _venom_gain(1, 30000, stack=4),
        _venom_gain(2, 13000),
        _venom_gain(2, 14500, stack=2),
        _venom_gain(3, 5000),
        _venom_gain(3, 6000, stack=2),
        _venom_stack_removed(3, 8000),
        _venom_gain(3, 13200, stack=2),
    ]
    damage_taken = [
        {"targetID": 1, "abilityGameID": 1289201, "timestamp": 13000},
        {"targetID": 1, "abilityGameID": 1308122, "timestamp": 13500},
        {"targetID": 2, "abilityGameID": 1289201, "timestamp": 13000},
        {"targetID": 2, "abilityGameID": 1289201, "timestamp": 14500},
        {"targetID": 3, "abilityGameID": 1308122, "timestamp": 5000},
        {"targetID": 3, "abilityGameID": 1308122, "timestamp": 6000},
        {"targetID": 3, "abilityGameID": 1289201, "timestamp": 13200},
    ]
    waves = [
        {
            "number": 1,
            "timestamp_ms": 13000,
            "end_ms": 14500,
            "soaks": [{"player": "Alice"}, {"player": "Bob"}, {"player": "Carol"}],
            "not_soaked": [],
            "dead": [],
        }
    ]
    causes = eternal_venom_stack_causes(debuffs, damage_taken, [], actor_lookup)
    histories = caustic_globule_set_stack_histories(waves, debuffs, causes, roster, [])[
        1
    ]
    assert {name: (h["stacks"], h["over_cap"]) for name, h in histories.items()} == {
        "Alice": (3, True),
        "Bob": (2, False),
        "Carol": (2, False),
    }
    alice = histories["Alice"]
    assert alice["cap"] == 2
    assert [(e["kind"], e["delta"], e["stacks"]) for e in alice["events"]] == [
        ("orb_soak", 1, 1),
        ("snake_aoe", 1, 2),
        ("wave", 1, 3),
    ]


def test_caustic_globule_set_stack_histories_labels_group_soak_removals() -> None:
    actor_lookup = build_actor_lookup(VENOM_ROSTER_ACTORS)
    roster = _venom_roster()
    # Set 2 (cap 3), Bob alive but didn't soak: 5 gains, one Group Soak removal -> 4, over.
    debuffs = [
        _venom_gain(2, 1000),
        _venom_gain(2, 2000, stack=2),
        _venom_gain(2, 3000, stack=3),
        _venom_stack_removed(2, 4000),
        _venom_gain(2, 5000, stack=3),
        _venom_gain(2, 6000, stack=4),
    ]
    waves = [
        {
            "number": 2,
            "timestamp_ms": 5500,
            "end_ms": 6000,
            "soaks": [],
            "not_soaked": [{"player": "Bob"}],
            "dead": [],
        }
    ]
    causes = eternal_venom_stack_causes(debuffs, [], [], actor_lookup)
    histories = caustic_globule_set_stack_histories(waves, debuffs, causes, roster, [])[
        2
    ]
    # Only players alive for the set (soaks + not_soaked) get a history.
    assert list(histories) == ["Bob"]
    bob = histories["Bob"]
    assert (bob["stacks"], bob["cap"], bob["over_cap"]) == (4, 3, True)
    assert [(e["kind"], e["delta"]) for e in bob["events"]][3] == ("group_soak", -1)


def test_caustic_globule_set_stack_histories_last_stack_removal_is_group_soak() -> None:
    actor_lookup = build_actor_lookup(VENOM_ROSTER_ACTORS)
    roster = _venom_roster()
    # A Group Soak taking Alice's only stack logs as removedebuff, not removedebuffstack; she
    # then picks up two orbs and a wave hit in set 1 -> 3, over the cap of 2.
    debuffs = [
        _venom_gain(1, 1000),
        {**_venom_stack_removed(1, 2000), "type": "removedebuff"},
        _venom_gain(1, 13000),
        _venom_gain(1, 13500, stack=2),
        _venom_gain(1, 14000, stack=3),
    ]
    waves = [
        {
            "number": 1,
            "timestamp_ms": 13000,
            "end_ms": 14000,
            "soaks": [{"player": "Alice"}],
            "not_soaked": [],
            "dead": [],
        }
    ]
    causes = eternal_venom_stack_causes(debuffs, [], [], actor_lookup)
    alice = caustic_globule_set_stack_histories(waves, debuffs, causes, roster, [])[1][
        "Alice"
    ]
    assert [(e["kind"], e["delta"], e["stacks"]) for e in alice["events"]][1] == (
        "group_soak",
        -1,
        0,
    )


def test_caustic_globule_set_stack_histories_lists_missed_group_soaks() -> None:
    actor_lookup = build_actor_lookup(VENOM_ROSTER_ACTORS)
    roster = _venom_roster()
    # Bob has 2 stacks when a Group Soak comes round at 4000 and he isn't hit by any of its
    # waves: listed as a 0-delta fail at 4000 carrying his running count. A second missed Group
    # Soak after the set's end isn't part of this set's history.
    debuffs = [
        _venom_gain(2, 1000),
        _venom_gain(2, 2000, stack=2),
        _venom_gain(2, 5000, stack=3),
    ]
    waves = [
        {
            "number": 1,
            "timestamp_ms": 5000,
            "end_ms": 6000,
            "soaks": [{"player": "Bob"}],
            "not_soaked": [],
            "dead": [],
        }
    ]
    soak_sequences = [
        {"start_timestamp_ms": 4000, "missed_entirely": [{"player": "Bob"}]},
        {"start_timestamp_ms": 60000, "missed_entirely": [{"player": "Bob"}]},
    ]
    causes = eternal_venom_stack_causes(debuffs, [], [], actor_lookup)
    bob = caustic_globule_set_stack_histories(
        waves, debuffs, causes, roster, soak_sequences
    )[1]["Bob"]
    assert [(e["timestamp_ms"], e["delta"], e["stacks"]) for e in bob["events"]] == [
        (1000, 1, 1),
        (2000, 1, 2),
        (4000, 0, 2),
        (5000, 1, 3),
    ]
    assert bob["events"][2]["kind"] == "missed_group_soak"
    assert (bob["stacks"], bob["over_cap"]) == (3, True)


def test_eternal_venom_orb_explosions_groups_nearby_hits_into_one_occurrence() -> None:
    name_to_id = {"Alice": 1, "Bob": 2, "Carol": 3}
    # Alice carries 3 stacks going into the explosion, Bob 1 -- lowest stacks first regardless
    # of the order violations came in.
    debuffs = [
        _venom_gain(1, 1000),
        _venom_gain(1, 2000, stack=2),
        _venom_gain(1, 3000, stack=3),
        _venom_gain(2, 4000),
    ]
    violations = [
        {
            "player": "Alice",
            "class": "Death Knight",
            "kind": "orb_exploded",
            "timestamp_ms": 5000,
        },
        {
            "player": "Bob",
            "class": "Priest",
            "kind": "orb_exploded",
            "timestamp_ms": 5010,
        },
        {
            "player": "Carol",
            "class": "Mage",
            "kind": "orb_exploded",
            "timestamp_ms": 9000,
        },
        # Not an explosion -- should be ignored entirely.
        {
            "player": "Alice",
            "class": "Death Knight",
            "kind": "wave",
            "timestamp_ms": 5005,
        },
    ]
    explosions = eternal_venom_orb_explosions(violations, debuffs, name_to_id)
    assert len(explosions) == 2
    assert explosions[0]["timestamp_ms"] == 5000
    assert explosions[0]["players"] == [
        {"player": "Bob", "class": "Priest", "stacks_before": 1},
        {"player": "Alice", "class": "Death Knight", "stacks_before": 3},
    ]
    assert explosions[1]["timestamp_ms"] == 9000
    assert explosions[1]["players"] == [
        {"player": "Carol", "class": "Mage", "stacks_before": 0}
    ]


def test_eternal_venom_orb_explosions_empty_with_no_explosions() -> None:
    name_to_id = {"Alice": 1}
    assert eternal_venom_orb_explosions([], [], name_to_id) == []
    assert (
        eternal_venom_orb_explosions(
            [
                {
                    "player": "Alice",
                    "class": "Death Knight",
                    "kind": "wave",
                    "timestamp_ms": 1,
                }
            ],
            [],
            name_to_id,
        )
        == []
    )


def test_eternal_venom_stack_cap_deaths_context_counts_fails_explosions_and_missed_soaks() -> (
    None
):
    deaths = [
        {"player": "Alice", "timestamp_ms": 10_000, "killing_ability_id": 1292348}
    ]
    violations = [
        {"player": "Alice", "kind": "wave", "timestamp_ms": 1000},
        {"player": "Alice", "kind": "beam_hit", "timestamp_ms": 2000},
        # A raid-wide orb explosion isn't Alice's own mistake, but still a stack she took.
        {"player": "Alice", "kind": "orb_exploded", "timestamp_ms": 3000},
        # A fail after the death shouldn't count toward it.
        {"player": "Alice", "kind": "wave", "timestamp_ms": 11_000},
    ]
    group_soak_sequences = [
        {
            "start_timestamp_ms": 4000,
            "missed_entirely": [{"player": "Alice", "class": "Death Knight"}],
        },
        # Outside the window -- shouldn't count.
        {
            "start_timestamp_ms": 20_000,
            "missed_entirely": [{"player": "Alice", "class": "Death Knight"}],
        },
    ]
    context = eternal_venom_stack_cap_deaths_context(
        deaths, violations, group_soak_sequences
    )
    assert context[10_000]["fails_by_kind"] == {"wave": 1, "beam_hit": 1}
    assert context[10_000]["orb_explosions"] == 1
    assert context[10_000]["missed_soaks"] == 1


def test_eternal_venom_stack_cap_deaths_context_scopes_to_since_previous_death() -> (
    None
):
    """Stacks reset on death, so a second stack-cap death for the same player (via battle rez)
    should only count what happened after their first death, not the whole pull."""
    deaths = [
        {"player": "Alice", "timestamp_ms": 5000, "killing_ability_id": 1292348},
        {"player": "Alice", "timestamp_ms": 15_000, "killing_ability_id": 1292348},
    ]
    violations = [
        {"player": "Alice", "kind": "wave", "timestamp_ms": 1000},
        {"player": "Alice", "kind": "wave", "timestamp_ms": 4000},
        {"player": "Alice", "kind": "wave", "timestamp_ms": 12_000},
    ]
    context = eternal_venom_stack_cap_deaths_context(deaths, violations, [])
    assert context[5000]["fails_by_kind"] == {"wave": 2}
    assert context[5000]["orb_explosions"] == 0
    assert context[5000]["missed_soaks"] == 0
    assert context[15_000]["fails_by_kind"] == {"wave": 1}


def test_eternal_venom_stack_cap_deaths_context_ignores_tick_deaths() -> None:
    deaths = [{"player": "Alice", "timestamp_ms": 5000, "killing_ability_id": 1290480}]
    violations = [{"player": "Alice", "kind": "wave", "timestamp_ms": 1000}]
    assert eternal_venom_stack_cap_deaths_context(deaths, violations, []) == {}


def test_coiled_altar_mind_control_deaths_flags_fall_death_during_mind_control() -> (
    None
):
    deaths = [{"player": "Alice", "timestamp_ms": 5000, "killing_ability_id": 3}]
    debuffs = [
        {
            "targetID": 1,
            "abilityGameID": 1297445,
            "type": "applydebuff",
            "timestamp": 1000,
        },
        {
            "targetID": 1,
            "abilityGameID": 1297445,
            "type": "removedebuff",
            "timestamp": 6000,
        },
    ]
    result = coiled_altar_mind_control_deaths(deaths, debuffs, {"Alice": 1})
    assert result == {5000}


def test_coiled_altar_mind_control_deaths_flags_unknown_ability_shortly_after_mc_fell_off() -> (
    None
):
    deaths = [{"player": "Alice", "timestamp_ms": 5000, "killing_ability_id": None}]
    debuffs = [
        {
            "targetID": 1,
            "abilityGameID": 1297445,
            "type": "applydebuff",
            "timestamp": 1000,
        },
        {
            "targetID": 1,
            "abilityGameID": 1297445,
            "type": "removedebuff",
            "timestamp": 4000,
        },
    ]
    result = coiled_altar_mind_control_deaths(deaths, debuffs, {"Alice": 1})
    assert result == {5000}


def test_coiled_altar_mind_control_deaths_ignores_real_killing_ability() -> None:
    deaths = [{"player": "Alice", "timestamp_ms": 5000, "killing_ability_id": 99}]
    debuffs = [
        {
            "targetID": 1,
            "abilityGameID": 1297445,
            "type": "applydebuff",
            "timestamp": 1000,
        }
    ]
    assert coiled_altar_mind_control_deaths(deaths, debuffs, {"Alice": 1}) == set()


def test_coiled_altar_mind_control_deaths_ignores_death_without_mind_control() -> None:
    deaths = [{"player": "Alice", "timestamp_ms": 5000, "killing_ability_id": 3}]
    assert coiled_altar_mind_control_deaths(deaths, [], {"Alice": 1}) == set()


def test_coiled_altar_mind_control_deaths_ignores_death_long_after_mc_fell_off() -> (
    None
):
    deaths = [{"player": "Alice", "timestamp_ms": 20_000, "killing_ability_id": 3}]
    debuffs = [
        {
            "targetID": 1,
            "abilityGameID": 1297445,
            "type": "applydebuff",
            "timestamp": 1000,
        },
        {
            "targetID": 1,
            "abilityGameID": 1297445,
            "type": "removedebuff",
            "timestamp": 4000,
        },
    ]
    assert coiled_altar_mind_control_deaths(deaths, debuffs, {"Alice": 1}) == set()


def test_coiled_altar_deathguard_deaths_flags_fall_shortly_after_cast() -> None:
    deaths = [{"player": "Alice", "timestamp_ms": 280000, "killing_ability_id": None}]
    boss_casts = [
        {"timestamp": 275000, "abilityGameID": 1304028, "type": "cast"},
    ]
    assert coiled_altar_deathguard_deaths(deaths, boss_casts) == {280000}


def test_coiled_altar_deathguard_deaths_ignores_real_killing_ability() -> None:
    deaths = [{"player": "Alice", "timestamp_ms": 280000, "killing_ability_id": 99}]
    boss_casts = [
        {"timestamp": 275000, "abilityGameID": 1304028, "type": "cast"},
    ]
    assert coiled_altar_deathguard_deaths(deaths, boss_casts) == set()


def test_coiled_altar_deathguard_deaths_ignores_death_without_cast() -> None:
    deaths = [{"player": "Alice", "timestamp_ms": 280000, "killing_ability_id": 3}]
    assert coiled_altar_deathguard_deaths(deaths, []) == set()


def test_coiled_altar_deathguard_deaths_ignores_death_long_after_cast() -> None:
    deaths = [{"player": "Alice", "timestamp_ms": 300000, "killing_ability_id": 3}]
    boss_casts = [
        {"timestamp": 275000, "abilityGameID": 1304028, "type": "cast"},
    ]
    assert coiled_altar_deathguard_deaths(deaths, boss_casts) == set()


def test_coiled_altar_deathguard_deaths_ignores_death_before_cast() -> None:
    deaths = [{"player": "Alice", "timestamp_ms": 274000, "killing_ability_id": 3}]
    boss_casts = [
        {"timestamp": 275000, "abilityGameID": 1304028, "type": "cast"},
    ]
    assert coiled_altar_deathguard_deaths(deaths, boss_casts) == set()


def test_coiled_altar_gravebound_deaths_flags_own_ghosts_uncollected() -> None:
    deaths = [{"player": "Alice", "timestamp_ms": 5010, "killing_ability_id": 1297906}]
    debuffs = [
        {
            "targetID": 1,
            "abilityGameID": 1286837,
            "type": "applydebuff",
            "timestamp": 1000,
        },
        {
            "targetID": 1,
            "abilityGameID": 1286837,
            "type": "removedebuff",
            "timestamp": 5000,
        },
    ]
    assert coiled_altar_gravebound_deaths(deaths, debuffs, {"Alice": 1}) == {5010}


def test_coiled_altar_gravebound_deaths_ignores_bystander_with_no_own_debuff() -> None:
    deaths = [{"player": "Alice", "timestamp_ms": 5010, "killing_ability_id": 1297906}]
    assert coiled_altar_gravebound_deaths(deaths, [], {"Alice": 1}) == set()


def test_coiled_altar_gravebound_deaths_ignores_unrelated_killing_ability() -> None:
    deaths = [{"player": "Alice", "timestamp_ms": 5010, "killing_ability_id": 99}]
    debuffs = [
        {
            "targetID": 1,
            "abilityGameID": 1286837,
            "type": "applydebuff",
            "timestamp": 1000,
        }
    ]
    assert coiled_altar_gravebound_deaths(deaths, debuffs, {"Alice": 1}) == set()


def test_coiled_altar_gravebound_deaths_ignores_death_long_after_debuff_fell_off() -> (
    None
):
    deaths = [
        {"player": "Alice", "timestamp_ms": 20_000, "killing_ability_id": 1308330}
    ]
    debuffs = [
        {
            "targetID": 1,
            "abilityGameID": 1286837,
            "type": "applydebuff",
            "timestamp": 1000,
        },
        {
            "targetID": 1,
            "abilityGameID": 1286837,
            "type": "removedebuff",
            "timestamp": 4000,
        },
    ]
    assert coiled_altar_gravebound_deaths(deaths, debuffs, {"Alice": 1}) == set()


def test_coiled_altar_wail_of_terror_interrupts_matches_latest_begincast() -> None:
    boss_casts = [
        {
            "timestamp": 1000,
            "type": "begincast",
            "abilityGameID": 1286399,
            "sourceID": 100,
            "sourceInstance": 1,
        },
        {
            "timestamp": 5000,
            "type": "begincast",
            "abilityGameID": 1286399,
            "sourceID": 100,
            "sourceInstance": 1,
        },
    ]
    interrupts = [
        {
            "timestamp": 6500,
            "sourceID": 1,
            "targetID": 100,
            "targetInstance": 1,
            "abilityGameID": 6552,
            "ability_name": "Pummel",
            "ability_icon": "ability_warrior_pummel.jpg",
            "extraAbilityGameID": 1286399,
        }
    ]
    actor_lookup = {1: {"name": "Alice", "class": "Warrior"}}
    entries = coiled_altar_wail_of_terror_interrupts(
        interrupts, boss_casts, actor_lookup
    )
    assert entries == [
        {
            "timestamp_ms": 6500,
            "player": "Alice",
            "class": "Warrior",
            "ability_id": 6552,
            "ability_name": "Pummel",
            "ability_icon": "ability_warrior_pummel.jpg",
            "elapsed_ms": 1500,
        }
    ]


def test_coiled_altar_wail_of_terror_interrupts_ignores_unrelated_interrupt() -> None:
    boss_casts = [
        {
            "timestamp": 1000,
            "type": "begincast",
            "abilityGameID": 1286399,
            "sourceID": 100,
            "sourceInstance": 1,
        }
    ]
    interrupts = [
        {
            "timestamp": 2000,
            "sourceID": 1,
            "targetID": 100,
            "targetInstance": 1,
            "abilityGameID": 6552,
            "extraAbilityGameID": 99999,
        }
    ]
    assert coiled_altar_wail_of_terror_interrupts(interrupts, boss_casts, {}) == []


def test_coiled_altar_wail_of_terror_interrupts_ignores_different_boss_instance() -> (
    None
):
    boss_casts = [
        {
            "timestamp": 1000,
            "type": "begincast",
            "abilityGameID": 1286399,
            "sourceID": 100,
            "sourceInstance": 2,
        }
    ]
    interrupts = [
        {
            "timestamp": 2000,
            "sourceID": 1,
            "targetID": 100,
            "targetInstance": 1,
            "abilityGameID": 6552,
            "extraAbilityGameID": 1286399,
        }
    ]
    assert coiled_altar_wail_of_terror_interrupts(interrupts, boss_casts, {}) == []


def test_coiled_altar_unnerving_fixation_violations_ignores_clustered_wave_clear() -> (
    None
):
    debuffs = [
        {
            "timestamp": 1000,
            "type": "applydebuff",
            "targetID": 1,
            "abilityGameID": 1285911,
        },
        {
            "timestamp": 1000,
            "type": "applydebuff",
            "targetID": 2,
            "abilityGameID": 1285911,
        },
        {
            "timestamp": 6000,
            "type": "removedebuff",
            "targetID": 1,
            "abilityGameID": 1285911,
        },
        {
            "timestamp": 6030,
            "type": "removedebuff",
            "targetID": 2,
            "abilityGameID": 1285911,
        },
    ]
    actor_lookup = {
        1: {"name": "Alice", "class": "Warrior"},
        2: {"name": "Bob", "class": "Priest"},
    }
    assert coiled_altar_unnerving_fixation_violations(debuffs, actor_lookup) == []


def test_coiled_altar_unnerving_fixation_violations_flags_mind_controlled_straggler() -> (
    None
):
    debuffs = [
        {
            "timestamp": 1000,
            "type": "applydebuff",
            "targetID": 1,
            "abilityGameID": 1285911,
        },
        {
            "timestamp": 1000,
            "type": "applydebuff",
            "targetID": 2,
            "abilityGameID": 1285911,
        },
        {
            "timestamp": 6000,
            "type": "removedebuff",
            "targetID": 1,
            "abilityGameID": 1285911,
        },
        {
            "timestamp": 6020,
            "type": "removedebuff",
            "targetID": 2,
            "abilityGameID": 1285911,
        },
        {
            "timestamp": 7000,
            "type": "applydebuff",
            "targetID": 1,
            "abilityGameID": 1285911,
        },
        {
            "timestamp": 9000,
            "type": "removedebuff",
            "targetID": 1,
            "abilityGameID": 1285911,
        },
        {
            "timestamp": 9000,
            "type": "applydebuff",
            "targetID": 1,
            "abilityGameID": 1297445,
        },
    ]
    actor_lookup = {
        1: {"name": "Alice", "class": "Warrior"},
        2: {"name": "Bob", "class": "Priest"},
    }
    result = coiled_altar_unnerving_fixation_violations(debuffs, actor_lookup)
    assert result == [
        {
            "player": "Alice",
            "class": "Warrior",
            "applied_ts": 7000,
            "removed_ts": 9000,
            "kind": "mind_controlled",
        }
    ]


def test_coiled_altar_unnerving_fixation_violations_flags_not_cleared_straggler() -> (
    None
):
    debuffs = [
        {
            "timestamp": 1000,
            "type": "applydebuff",
            "targetID": 1,
            "abilityGameID": 1285911,
        },
        {
            "timestamp": 1000,
            "type": "applydebuff",
            "targetID": 2,
            "abilityGameID": 1285911,
        },
        {
            "timestamp": 1000,
            "type": "applydebuff",
            "targetID": 3,
            "abilityGameID": 1285911,
        },
        {
            "timestamp": 6000,
            "type": "removedebuff",
            "targetID": 2,
            "abilityGameID": 1285911,
        },
        {
            "timestamp": 6020,
            "type": "removedebuff",
            "targetID": 3,
            "abilityGameID": 1285911,
        },
        {
            "timestamp": 20000,
            "type": "removedebuff",
            "targetID": 1,
            "abilityGameID": 1285911,
        },
    ]
    actor_lookup = {
        1: {"name": "Alice", "class": "Warrior"},
        2: {"name": "Bob", "class": "Priest"},
        3: {"name": "Carol", "class": "Mage"},
    }
    result = coiled_altar_unnerving_fixation_violations(debuffs, actor_lookup)
    assert result == [
        {
            "player": "Alice",
            "class": "Warrior",
            "applied_ts": 1000,
            "removed_ts": 20000,
            "kind": "not_cleared",
        }
    ]


def _fixation(ts: int, kind: str, target: int, ghost: int) -> dict:
    return {
        "timestamp": ts,
        "type": kind,
        "targetID": target,
        "sourceID": 123,
        "sourceInstance": ghost,
        "abilityGameID": 1285911,
    }


def _resonance(ts: int, kind: str, target: int) -> dict:
    return {
        "timestamp": ts,
        "type": kind,
        "targetID": target,
        "sourceID": 122,
        "abilityGameID": 1310744,
    }


GHOST_ACTORS = {
    1: {"name": "Alice", "class": "Warrior"},
    2: {"name": "Bob", "class": "Priest"},
    3: {"name": "Carol", "class": "Mage"},
    4: {"name": "Dave", "class": "Rogue"},
}


def _hit(player: str, cls: str, ts: int, death_ts: int | None, initial: bool) -> dict:
    return {
        "player": player,
        "class": cls,
        "timestamp_ms": ts,
        "death_ts": death_ts,
        "initial": initial,
    }


def test_coiled_altar_ghost_collisions_pairs_two_ghosts_landing_apart() -> None:
    debuffs = [
        _fixation(1000, "applydebuff", 1, 5),
        _fixation(1000, "applydebuff", 2, 6),
        _resonance(10000, "applydebuff", 1),
        _resonance(10800, "applydebuff", 2),
        _resonance(11000, "removedebuff", 1),
        _fixation(11000, "removedebuff", 1, 5),
        _resonance(15800, "removedebuff", 2),
    ]
    deaths = [{"player": "Alice", "timestamp_ms": 11020}]
    assert coiled_altar_ghost_collisions(debuffs, deaths, GHOST_ACTORS) == [
        {
            "timestamp_ms": 10000,
            "ghosts": [
                {"hits": [_hit("Alice", "Warrior", 10000, 11020, True)]},
                {"hits": [_hit("Bob", "Priest", 10800, None, True)]},
            ],
        }
    ]


def test_coiled_altar_ghost_collisions_chains_stacked_ghost_onto_new_target() -> None:
    debuffs = [
        _fixation(1000, "applydebuff", 1, 5),
        _fixation(1000, "applydebuff", 2, 6),
        _resonance(10000, "applydebuff", 1),
        _resonance(10000, "applydebuff", 2),
        _resonance(11000, "removedebuff", 1),
        _fixation(11000, "removedebuff", 1, 5),
        _fixation(11010, "applydebuff", 3, 5),
        _resonance(11000, "removedebuff", 2),
        _fixation(11000, "removedebuff", 2, 6),
        _resonance(16000, "applydebuff", 3),
        _resonance(17000, "removedebuff", 3),
    ]
    deaths = [
        {"player": "Alice", "timestamp_ms": 11020},
        {"player": "Bob", "timestamp_ms": 11030},
        {"player": "Carol", "timestamp_ms": 17020},
    ]
    collisions = coiled_altar_ghost_collisions(debuffs, deaths, GHOST_ACTORS)
    assert collisions == [
        {
            "timestamp_ms": 10000,
            "ghosts": [
                {
                    "hits": [
                        _hit("Alice", "Warrior", 10000, 11020, True),
                        _hit("Carol", "Mage", 16000, 17020, False),
                    ]
                },
                {"hits": [_hit("Bob", "Priest", 10000, 11030, True)]},
            ],
        }
    ]
    assert coiled_altar_ghost_collision_deaths(collisions) == {
        ("Alice", 11020): {
            "collision_ts": 10000,
            "partners": [{"player": "Bob", "class": "Priest"}],
        },
        ("Bob", 11030): {
            "collision_ts": 10000,
            "partners": [{"player": "Alice", "class": "Warrior"}],
        },
        ("Carol", 17020): {"collision_ts": 10000, "partners": None},
    }


def test_coiled_altar_ghost_collisions_splits_after_chain_window() -> None:
    debuffs = [
        _fixation(1000, "applydebuff", 1, 5),
        _resonance(10000, "applydebuff", 1),
        _resonance(15000, "removedebuff", 1),
        _resonance(20001, "applydebuff", 1),
        _resonance(25001, "removedebuff", 1),
    ]
    collisions = coiled_altar_ghost_collisions(debuffs, [], GHOST_ACTORS)
    assert [c["timestamp_ms"] for c in collisions] == [10000, 20001]


def test_coiled_altar_ghost_collisions_new_ghosts_after_pair_window_start_new_collision() -> (
    None
):
    debuffs = [
        _fixation(1000, "applydebuff", 1, 5),
        _fixation(1000, "applydebuff", 2, 6),
        _resonance(10000, "applydebuff", 1),
        _resonance(15000, "removedebuff", 1),
        _resonance(11001, "applydebuff", 2),
        _resonance(16001, "removedebuff", 2),
    ]
    collisions = coiled_altar_ghost_collisions(debuffs, [], GHOST_ACTORS)
    assert [c["timestamp_ms"] for c in collisions] == [10000, 11001]


def test_coiled_altar_ghost_collisions_attributes_recently_fallen_off_fixation() -> (
    None
):
    debuffs = [
        _fixation(1000, "applydebuff", 1, 5),
        _fixation(9600, "removedebuff", 1, 5),
        _fixation(9610, "applydebuff", 3, 5),
        _resonance(10000, "applydebuff", 1),
        _resonance(15000, "removedebuff", 1),
        _resonance(14000, "applydebuff", 3),
        _resonance(19000, "removedebuff", 3),
    ]
    collisions = coiled_altar_ghost_collisions(debuffs, [], GHOST_ACTORS)
    assert [
        [h["player"] for g in c["ghosts"] for h in g["hits"]] for c in collisions
    ] == [["Alice", "Carol"]]


def test_coiled_altar_ghost_collisions_ignores_death_long_after_resonance() -> None:
    debuffs = [
        _fixation(1000, "applydebuff", 1, 5),
        _resonance(10000, "applydebuff", 1),
        _resonance(15000, "removedebuff", 1),
    ]
    deaths = [{"player": "Alice", "timestamp_ms": 15251}]
    collisions = coiled_altar_ghost_collisions(debuffs, deaths, GHOST_ACTORS)
    assert collisions[0]["ghosts"][0]["hits"][0]["death_ts"] is None
    assert coiled_altar_ghost_collision_deaths(collisions) == {}


def test_coiled_altar_ghost_collisions_empty_without_resonance() -> None:
    debuffs = [_fixation(1000, "applydebuff", 1, 5)]
    assert coiled_altar_ghost_collisions(debuffs, [], GHOST_ACTORS) == []


def _facing(ts: int, player: int, facing: int, x: int = 0, y: int = 0) -> dict:
    return {
        "timestamp": ts,
        "type": "damage",
        "targetID": player,
        "resourceActor": 2,
        "x": x,
        "y": y,
        "facing": facing,
    }


def _spawn(ghost: int, x: int, y: int) -> dict:
    return {"timestamp": 900, "sourceID": 123, "sourceInstance": ghost, "x": x, "y": y}


TWO_GHOST_COLLISION_DEBUFFS = [
    _fixation(1000, "applydebuff", 1, 5),
    _fixation(1000, "applydebuff", 2, 6),
    _resonance(10000, "applydebuff", 1),
    _resonance(10000, "applydebuff", 2),
    _resonance(15000, "removedebuff", 1),
    _resonance(15000, "removedebuff", 2),
]


def _movers(
    debuffs: list[dict], spawns: list[dict], position_events: list[dict]
) -> dict:
    collisions = coiled_altar_ghost_collisions(debuffs, [], GHOST_ACTORS)
    return coiled_altar_ghost_movers(
        collisions, debuffs, spawns, [position_events], GHOST_ACTORS
    )


def test_coiled_altar_ghost_movers_names_player_turned_away_from_their_ghost() -> None:
    # Both players stand at the origin with their ghost spawned due +x. Alice faces it
    # (facing 0); Bob turns to face -x (facing pi) in the last 3s.
    spawns = [_spawn(5, 1000, 0), _spawn(6, 1000, 0)]
    position_events = [_facing(9000, 1, 0), _facing(9000, 2, 0), _facing(9500, 2, 314)]
    assert _movers(TWO_GHOST_COLLISION_DEBUFFS, spawns, position_events) == {
        10000: {
            "turns": [
                {"player": "Alice", "class": "Warrior", "degrees": 0},
                {"player": "Bob", "class": "Priest", "degrees": 180},
            ],
            "movers": ["Bob"],
        }
    }


def test_coiled_altar_ghost_movers_reads_inverted_y_axis() -> None:
    # Ghost spawned at higher raw y: WCL's y is inverted, so facing it is atan2(-dy, 0) = -pi/2.
    spawns = [_spawn(5, 0, 1000), _spawn(6, 1000, 0)]
    position_events = [_facing(9000, 1, -157), _facing(9000, 2, 157)]
    result = _movers(TWO_GHOST_COLLISION_DEBUFFS, spawns, position_events)
    assert [t["degrees"] for t in result[10000]["turns"]] == [0, 90]
    assert result[10000]["movers"] == ["Bob"]


def test_coiled_altar_ghost_movers_flags_everyone_well_past_threshold() -> None:
    spawns = [_spawn(5, 1000, 0), _spawn(6, 1000, 0)]
    position_events = [_facing(9000, 1, 157), _facing(9000, 2, 314)]
    result = _movers(TWO_GHOST_COLLISION_DEBUFFS, spawns, position_events)
    assert result[10000]["movers"] == ["Bob", "Alice"]


def test_coiled_altar_ghost_movers_ignores_turns_before_window() -> None:
    spawns = [_spawn(5, 1000, 0), _spawn(6, 1000, 0)]
    position_events = [
        _facing(6999, 1, 314),
        _facing(9000, 1, 0),
        _facing(9000, 2, 50),
    ]
    result = _movers(TWO_GHOST_COLLISION_DEBUFFS, spawns, position_events)
    assert [t["degrees"] for t in result[10000]["turns"]] == [0, 29]
    assert result[10000]["movers"] == ["Bob"]


def test_coiled_altar_ghost_movers_skips_ghost_that_had_an_earlier_target() -> None:
    # Ghost 5 chased Carol first, so it may have moved off its spawn before reaching Alice.
    debuffs = [
        _fixation(500, "applydebuff", 3, 5),
        _fixation(900, "removedebuff", 3, 5),
        _fixation(1000, "applydebuff", 1, 5),
        *TWO_GHOST_COLLISION_DEBUFFS[1:],
    ]
    spawns = [_spawn(5, 1000, 0), _spawn(6, 1000, 0)]
    position_events = [_facing(9000, 1, 314), _facing(9000, 2, 0)]
    result = _movers(debuffs, spawns, position_events)
    assert [t["degrees"] for t in result[10000]["turns"]] == [None, 0]
    assert result[10000]["movers"] == []


def test_coiled_altar_ghost_movers_needs_spawn_positions() -> None:
    position_events = [_facing(9000, 1, 314), _facing(9000, 2, 0)]
    result = _movers(TWO_GHOST_COLLISION_DEBUFFS, [], position_events)
    assert [t["degrees"] for t in result[10000]["turns"]] == [None, None]
    assert result[10000]["movers"] == []


def test_coiled_altar_unnerving_fixation_violations_skips_ghost_collision_death() -> (
    None
):
    debuffs = [
        _fixation(1000, "applydebuff", 1, 5),
        _fixation(1000, "applydebuff", 2, 6),
        _fixation(1000, "applydebuff", 3, 7),
        _resonance(10000, "applydebuff", 1),
        _resonance(11000, "removedebuff", 1),
        _fixation(11004, "removedebuff", 1, 5),
        _fixation(20000, "removedebuff", 2, 6),
        _fixation(20010, "removedebuff", 3, 7),
    ]
    assert coiled_altar_unnerving_fixation_violations(debuffs, GHOST_ACTORS) == []


COILED_ALTAR_ACTOR_LOOKUP = {
    1: {"name": "Alice", "class": "Death Knight"},
    2: {"name": "Bob", "class": "Priest"},
    3: {"name": "Carol", "class": "Mage"},
    4: {"name": "Dave", "class": "Warrior"},
    5: {"name": "Erin", "class": "Druid"},
    6: {"name": "Frank", "class": "Rogue"},
}
COILED_ALTAR_ROSTER = [
    {"id": tid, "name": info["name"], "class": info["class"]}
    for tid, info in COILED_ALTAR_ACTOR_LOOKUP.items()
]


def test_coiled_altar_soak_sequences_clusters_one_occurrence_and_flags_enough() -> None:
    damage_taken = [
        {"abilityGameID": 1283594, "targetID": tid, "timestamp": 1000 + tid}
        for tid in (1, 2, 3, 4, 5)
    ]
    sequences = coiled_altar_soak_sequences(
        damage_taken, [], COILED_ALTAR_ACTOR_LOOKUP, {}, COILED_ALTAR_ROSTER
    )
    assert len(sequences) == 1
    assert sequences[0]["timestamp_ms"] == 1001
    assert sequences[0]["group"] == 1
    assert [p["player"] for p in sequences[0]["soaked"]] == [
        "Alice",
        "Bob",
        "Carol",
        "Dave",
        "Erin",
    ]
    assert all(p["already_marked"] is False for p in sequences[0]["soaked"])
    assert sequences[0]["enough"] is True


def test_coiled_altar_soak_sequences_flags_not_enough_and_splits_far_apart_events() -> (
    None
):
    damage_taken = [
        {"abilityGameID": 1283594, "targetID": 1, "timestamp": 1000},
        {"abilityGameID": 1283594, "targetID": 2, "timestamp": 1010},
        {"abilityGameID": 1283606, "targetID": 3, "timestamp": 1020},
    ] + [
        # A second, separate occurrence far later.
        {"abilityGameID": 1299296, "targetID": tid, "timestamp": 200_000 + tid}
        for tid in (1, 2, 3, 4, 5)
    ]
    sequences = coiled_altar_soak_sequences(
        damage_taken, [], COILED_ALTAR_ACTOR_LOOKUP, {}, COILED_ALTAR_ROSTER
    )
    assert len(sequences) == 2
    assert [p["player"] for p in sequences[0]["soaked"]] == ["Alice", "Bob"]
    assert sequences[0]["enough"] is False
    assert sequences[0]["group"] == 1
    assert sequences[1]["enough"] is True
    assert sequences[1]["group"] == 2


def test_coiled_altar_soak_sequences_flags_already_marked_second_hit() -> None:
    # Alice is hit in occurrence 1 (marking her), then hit again in occurrence 2 while that
    # mark is still open -- fatal even though occurrence 2 alone has enough soakers.
    damage_taken = [
        {"abilityGameID": 1283594, "targetID": 1, "timestamp": 1000},
    ] + [
        {"abilityGameID": 1283594, "targetID": tid, "timestamp": 100_000 + tid}
        for tid in (1, 2, 3, 4, 5)
    ]
    debuffs = [
        {
            "targetID": 1,
            "abilityGameID": 1307425,
            "type": "applydebuff",
            "timestamp": 1000,
        },
        # Never removed before occurrence 2 lands.
    ]
    sequences = coiled_altar_soak_sequences(
        damage_taken, debuffs, COILED_ALTAR_ACTOR_LOOKUP, {}, COILED_ALTAR_ROSTER
    )
    assert len(sequences) == 2
    alice_occ2 = next(p for p in sequences[1]["soaked"] if p["player"] == "Alice")
    assert alice_occ2["already_marked"] is True
    bob_occ2 = next(p for p in sequences[1]["soaked"] if p["player"] == "Bob")
    assert bob_occ2["already_marked"] is False


def test_coiled_altar_soak_sequences_lists_dead_roster_members() -> None:
    # Frank died before the pull's only occurrence and isn't part of the soaked group --
    # should show up as dead, not silently vanish from the roster.
    damage_taken = [
        {"abilityGameID": 1283594, "targetID": tid, "timestamp": 1000 + tid}
        for tid in (1, 2, 3, 4, 5)
    ]
    deaths_by_player = {"Frank": {"timestamp_ms": 500}}
    sequences = coiled_altar_soak_sequences(
        damage_taken,
        [],
        COILED_ALTAR_ACTOR_LOOKUP,
        deaths_by_player,
        COILED_ALTAR_ROSTER,
    )
    assert [p["player"] for p in sequences[0]["dead"]] == ["Frank"]


def test_coiled_altar_soak_sequences_omits_alive_but_unassigned_from_dead() -> None:
    # Bob is alive but simply not soaking this occurrence (it's the other group's turn) --
    # shouldn't be listed as dead.
    damage_taken = [
        {"abilityGameID": 1283594, "targetID": tid, "timestamp": 1000 + tid}
        for tid in (1, 3, 4, 5, 6)
    ]
    sequences = coiled_altar_soak_sequences(
        damage_taken, [], COILED_ALTAR_ACTOR_LOOKUP, {}, COILED_ALTAR_ROSTER
    )
    assert sequences[0]["dead"] == []


def test_coiled_altar_soak_sequences_identifies_target_per_occurrence() -> None:
    # Carol carries the Guillotine targeting debuff ~5s before occurrence 1, Erin the Grim
    # Guillotine one before occurrence 2; Alice's application long before occurrence 1 is out
    # of the lookback window and must not be picked up.
    damage_taken = [
        {"abilityGameID": 1283594, "targetID": tid, "timestamp": 50_000 + tid}
        for tid in (1, 2, 3, 4, 5)
    ] + [
        {"abilityGameID": 1299296, "targetID": tid, "timestamp": 200_000 + tid}
        for tid in (2, 3, 4, 5, 6)
    ]
    debuffs = [
        {
            "type": "applydebuff",
            "abilityGameID": 1283485,
            "targetID": 1,
            "timestamp": 10_000,
        },
        {
            "type": "applydebuff",
            "abilityGameID": 1283485,
            "targetID": 3,
            "timestamp": 45_000,
        },
        {
            "type": "removedebuff",
            "abilityGameID": 1283485,
            "targetID": 3,
            "timestamp": 50_003,
        },
        {
            "type": "applydebuff",
            "abilityGameID": 1299266,
            "targetID": 5,
            "timestamp": 195_000,
        },
    ]
    sequences = coiled_altar_soak_sequences(
        damage_taken, debuffs, COILED_ALTAR_ACTOR_LOOKUP, {}, COILED_ALTAR_ROSTER
    )
    assert sequences[0]["target"] == {"player": "Carol", "class": "Mage"}
    assert sequences[1]["target"] == {"player": "Erin", "class": "Druid"}


def test_coiled_altar_soak_sequences_target_none_without_targeting_debuff() -> None:
    damage_taken = [
        {"abilityGameID": 1283594, "targetID": tid, "timestamp": 50_000 + tid}
        for tid in (1, 2, 3, 4, 5)
    ]
    debuffs = [
        # Applied after the hit lands, so it belongs to no earlier occurrence.
        {
            "type": "applydebuff",
            "abilityGameID": 1283485,
            "targetID": 2,
            "timestamp": 60_000,
        },
    ]
    sequences = coiled_altar_soak_sequences(
        damage_taken, debuffs, COILED_ALTAR_ACTOR_LOOKUP, {}, COILED_ALTAR_ROSTER
    )
    assert sequences[0]["target"] is None


def test_coiled_altar_soak_participation_empty_before_second_occurrence() -> None:
    sequences = [
        {"timestamp_ms": 1000, "soaked": [{"player": "Alice", "class": "Death Knight"}]}
    ]
    assert coiled_altar_soak_participation(sequences, {}, COILED_ALTAR_ROSTER) == {}


def test_coiled_altar_soak_participation_splits_missed_from_dead() -> None:
    sequences = [
        {
            "timestamp_ms": 1000,
            "soaked": [{"player": "Alice", "class": "Death Knight"}],
        },
        {"timestamp_ms": 2000, "soaked": [{"player": "Bob", "class": "Priest"}]},
    ]
    deaths_by_player = {"Carol": {"timestamp_ms": 500}}
    result = coiled_altar_soak_participation(
        sequences, deaths_by_player, COILED_ALTAR_ROSTER
    )
    assert [p["player"] for p in result["dead"]] == ["Carol"]
    assert [p["player"] for p in result["missed"]] == ["Dave", "Erin", "Frank"]


def test_coiled_altar_soak_death_context_soaked_kill_excludes_self_from_co_soakers() -> (
    None
):
    sequences = [
        {
            "timestamp_ms": 1000,
            "soaked": [
                {"player": "Alice", "class": "Death Knight", "already_marked": False},
                {"player": "Bob", "class": "Priest", "already_marked": False},
            ],
            "enough": False,
        }
    ]
    deaths_by_player = {"Alice": {"timestamp_ms": 1005, "killing_ability_id": 1283594}}
    context = coiled_altar_soak_death_context(sequences, deaths_by_player)
    assert context["Alice"]["kind"] == "soaked"
    assert context["Alice"]["enough"] is False
    assert context["Alice"]["already_marked"] is False
    assert [p["player"] for p in context["Alice"]["co_soakers"]] == ["Bob"]


def test_coiled_altar_soak_death_context_unsoaked_kill_lists_whole_soak_group() -> None:
    sequences = [
        {
            "timestamp_ms": 1000,
            "soaked": [
                {"player": "Alice", "class": "Death Knight", "already_marked": False},
                {"player": "Bob", "class": "Priest", "already_marked": False},
            ],
            "enough": False,
        }
    ]
    deaths_by_player = {"Carol": {"timestamp_ms": 1010, "killing_ability_id": 1283606}}
    context = coiled_altar_soak_death_context(sequences, deaths_by_player)
    assert context["Carol"]["kind"] == "unsoaked"
    assert context["Carol"]["already_marked"] is False
    assert [p["player"] for p in context["Carol"]["co_soakers"]] == ["Alice", "Bob"]


def test_coiled_altar_soak_death_context_flags_already_marked_soak_death() -> None:
    sequences = [
        {
            "timestamp_ms": 1000,
            "soaked": [
                {"player": "Alice", "class": "Death Knight", "already_marked": True},
                {"player": "Bob", "class": "Priest", "already_marked": False},
            ],
            "enough": True,
        }
    ]
    deaths_by_player = {"Alice": {"timestamp_ms": 1005, "killing_ability_id": 1283594}}
    context = coiled_altar_soak_death_context(sequences, deaths_by_player)
    assert context["Alice"]["already_marked"] is True


def test_group_soak_death_context_matches_fatal_wave_and_lists_co_soakers() -> None:
    # Alice soaks wave 1 (survivable, 5000) and is hit again on wave 2 (85300) alongside Bob --
    # the second hit is what kills her, at 85310, ten ms after the wave itself lands.
    soak_sequences = [
        {
            "start_timestamp_ms": 5000,
            "waves": [
                {
                    "timestamp_ms": 5000,
                    "wave_number": 1,
                    "soaked": [{"player": "Alice", "class": "Death Knight"}],
                },
                {
                    "timestamp_ms": 85300,
                    "wave_number": 2,
                    "soaked": [
                        {"player": "Alice", "class": "Death Knight"},
                        {"player": "Bob", "class": "Priest"},
                    ],
                },
                {
                    "timestamp_ms": 85305,
                    "wave_number": 3,
                    "soaked": [{"player": "Carol", "class": "Mage"}],
                },
            ],
            "missed_entirely": [],
            "dead": [],
        }
    ]
    deaths_by_player = {
        "Alice": {"killing_ability_id": 1290662, "timestamp_ms": 85310},
    }
    context = group_soak_death_context(soak_sequences, deaths_by_player)
    assert context == {
        "Alice": {
            "wave_number": 2,
            "co_soakers": [{"player": "Bob", "class": "Priest"}],
        }
    }


def test_group_soak_death_context_ignores_deaths_from_other_abilities() -> None:
    soak_sequences = [
        {
            "start_timestamp_ms": 5000,
            "waves": [
                {
                    "timestamp_ms": 5000,
                    "wave_number": 1,
                    "soaked": [{"player": "Alice", "class": "Death Knight"}],
                }
            ],
            "missed_entirely": [],
            "dead": [],
        }
    ]
    deaths_by_player = {"Alice": {"killing_ability_id": 1290336, "timestamp_ms": 5010}}
    assert group_soak_death_context(soak_sequences, deaths_by_player) == {}


def test_group_soak_death_context_omits_unmatched_group_soak_death() -> None:
    deaths_by_player = {"Alice": {"killing_ability_id": 1290662, "timestamp_ms": 5010}}
    assert group_soak_death_context([], deaths_by_player) == {}


SPECTRAL_COILS_ACTOR_LOOKUP = {
    1: {"name": "Ann", "class": "Warrior"},
    2: {"name": "Bea", "class": "Priest"},
    3: {"name": "Cal", "class": "Mage"},
    4: {"name": "Dot", "class": "Druid"},
    5: {"name": "Eli", "class": "Rogue"},
    6: {"name": "Fox", "class": "Hunter"},
}
SPECTRAL_COILS_ROSTER = [
    {"id": tid, "name": info["name"], "class": info["class"]}
    for tid, info in SPECTRAL_COILS_ACTOR_LOOKUP.items()
]
SPECTRAL_COILS_ROSTER_4 = SPECTRAL_COILS_ROSTER[:4]  # Ann, Bea, Cal, Dot


def _coil_slam(ts: int) -> dict:
    return {"abilityGameID": 1299010, "type": "cast", "timestamp": ts}


def _soul_constrictor(target_id: int, ts: int) -> dict:
    return {
        "abilityGameID": 1300685,
        "type": "applydebuff",
        "targetID": target_id,
        "timestamp": ts,
    }


def test_spectral_coils_soak_pairs_empty_without_slam_casts() -> None:
    assert (
        spectral_coils_soak_pairs(
            [], [], {}, SPECTRAL_COILS_ACTOR_LOOKUP, SPECTRAL_COILS_ROSTER
        )
        == []
    )


def test_spectral_coils_soak_pairs_reads_soakers_from_debuff_applies() -> None:
    boss_casts = [_coil_slam(10_000), _coil_slam(13_000)]
    debuffs = [
        _soul_constrictor(1, 10_050),
        _soul_constrictor(2, 10_100),
        _soul_constrictor(3, 13_050),
        _soul_constrictor(4, 13_100),
    ]
    pairs = spectral_coils_soak_pairs(
        boss_casts, debuffs, {}, SPECTRAL_COILS_ACTOR_LOOKUP, SPECTRAL_COILS_ROSTER_4
    )
    assert len(pairs) == 1
    pair = pairs[0]
    assert pair["phase"] == 1
    assert pair["pair_number"] == 1
    # A complete pair (both slams landed) is judged on its own.
    assert pair["flagged"] is True
    assert [p["player"] for p in pair["soaked_first"]] == ["Ann", "Bea"]
    assert [p["player"] for p in pair["soaked_second"]] == ["Cal", "Dot"]
    assert pair["missed"] == []


def test_spectral_coils_soak_pairs_flags_every_living_non_soaker() -> None:
    boss_casts = [_coil_slam(10_000), _coil_slam(13_000)]
    # Ann soaks the first slam, Cal the second; Bea and Dot are alive and soak neither.
    debuffs = [_soul_constrictor(1, 10_050), _soul_constrictor(3, 13_050)]
    pairs = spectral_coils_soak_pairs(
        boss_casts, debuffs, {}, SPECTRAL_COILS_ACTOR_LOOKUP, SPECTRAL_COILS_ROSTER_4
    )
    assert [p["player"] for p in pairs[0]["missed"]] == ["Bea", "Dot"]
    # Only one pair in the phase and neither misser soaked, so which slam was theirs is unknown.
    assert {p["slot"] for p in pairs[0]["missed"]} == {"either"}


def test_spectral_coils_soak_pairs_incomplete_pair_is_not_flagged() -> None:
    boss_casts = [_coil_slam(10_000)]  # pull ended before the second slam
    debuffs = [_soul_constrictor(1, 10_050)]
    pair = spectral_coils_soak_pairs(
        boss_casts, debuffs, {}, SPECTRAL_COILS_ACTOR_LOOKUP, SPECTRAL_COILS_ROSTER_4
    )[0]
    assert pair["second_timestamp_ms"] is None
    assert pair["flagged"] is False
    assert pair["missed"] == []


def test_spectral_coils_soak_pairs_slot_inferred_from_where_the_player_soaked() -> None:
    boss_casts = [
        _coil_slam(10_000),
        _coil_slam(13_000),
        _coil_slam(105_000),
        _coil_slam(108_000),
    ]
    debuffs = [
        # Pair 1: Ann + Bea first, Cal + Dot second.
        _soul_constrictor(1, 10_050),
        _soul_constrictor(2, 10_050),
        _soul_constrictor(3, 13_050),
        _soul_constrictor(4, 13_050),
        # Pair 2: only Ann covers the first slam; Bea no-shows it.
        _soul_constrictor(1, 105_050),
        _soul_constrictor(3, 108_050),
        _soul_constrictor(4, 108_050),
    ]
    pairs = spectral_coils_soak_pairs(
        boss_casts, debuffs, {}, SPECTRAL_COILS_ACTOR_LOOKUP, SPECTRAL_COILS_ROSTER_4
    )
    # Bea soaked the first slam of pair 1, so the miss is tagged to the first slam.
    assert pairs[1]["missed"] == [
        {"player": "Bea", "class": "Priest", "team": None, "slot": "first"}
    ]


def test_spectral_coils_soak_pairs_reconciles_dead_and_missed_to_roster() -> None:
    boss_casts = [
        _coil_slam(10_000),
        _coil_slam(13_000),
        _coil_slam(105_000),
        _coil_slam(108_000),
    ]
    debuffs = [
        _soul_constrictor(1, 10_050),
        _soul_constrictor(2, 10_050),
        _soul_constrictor(3, 13_050),
        _soul_constrictor(4, 13_050),
        # Pair 2: Ann + Bea first, only Cal second. Dot is dead by now.
        _soul_constrictor(1, 105_050),
        _soul_constrictor(2, 105_050),
        _soul_constrictor(3, 108_050),
    ]
    deaths_by_player = {"Dot": {"timestamp_ms": 90_000}}
    pair = spectral_coils_soak_pairs(
        boss_casts,
        debuffs,
        deaths_by_player,
        SPECTRAL_COILS_ACTOR_LOOKUP,
        SPECTRAL_COILS_ROSTER_4,
    )[1]
    assert [p["player"] for p in pair["dead"]] == ["Dot"]
    assert pair["missed"] == []
    soaked = {p["player"] for p in pair["soaked_first"]} | {
        p["player"] for p in pair["soaked_second"]
    }
    assert len(soaked) + len(pair["missed"]) + len(pair["dead"]) == len(
        SPECTRAL_COILS_ROSTER_4
    )


SERPENTS_BITE_ACTOR_LOOKUP = {
    1: {"name": "Ann", "class": "Warrior"},  # marked, pool at x=0
    2: {"name": "Bea", "class": "Priest"},  # marked, pool at x=1000
    3: {"name": "Cal", "class": "Mage"},  # marked, pool at x=2000
    4: {"name": "Dot", "class": "Druid"},  # soaks Ann
    5: {"name": "Eli", "class": "Rogue"},  # soaks Bea
    6: {"name": "Fox", "class": "Hunter"},  # soaks Cal
    7: {"name": "Gus", "class": "Monk"},  # alive, never soaks
    8: {"name": "Hal", "class": "Shaman"},  # dead before the cast
}
SERPENTS_BITE_ROSTER = [
    {"id": tid, "name": info["name"], "class": info["class"]}
    for tid, info in SERPENTS_BITE_ACTOR_LOOKUP.items()
]
_SB_POOL_X = {1: 0.0, 2: 1000.0, 3: 2000.0}


def _sb_cast(ts: int) -> dict:
    return {"abilityGameID": 1295905, "type": "cast", "timestamp": ts}


def _sb_mark(target_id: int, ts: int) -> dict:
    return {
        "abilityGameID": 1288879,
        "type": "applydebuff",
        "targetID": target_id,
        "timestamp": ts,
    }


def _sb_leech(target_id: int, ts: int, x: float | None, amount: float = 1000.0) -> dict:
    event = {
        "abilityGameID": 1293146,
        "targetID": target_id,
        "timestamp": ts,
        "amount": amount,
    }
    if x is not None:
        event["x"] = x
        event["y"] = 0.0
    return event


def _sb_leech_run(target_id: int, x: float | None, t0: int, count: int) -> list[dict]:
    return [_sb_leech(target_id, t0 + 500 + i * 1000, x) for i in range(count)]


def test_serpents_bite_soaks_empty_without_cast() -> None:
    assert (
        serpents_bite_soaks(
            [],
            [_sb_mark(1, 100_000)],
            [],
            {},
            SERPENTS_BITE_ACTOR_LOOKUP,
            SERPENTS_BITE_ROSTER,
        )
        == []
    )


def test_serpents_bite_soaks_empty_without_marks() -> None:
    assert (
        serpents_bite_soaks(
            [_sb_cast(99_000)],
            [],
            [],
            {},
            SERPENTS_BITE_ACTOR_LOOKUP,
            SERPENTS_BITE_ROSTER,
        )
        == []
    )


def test_serpents_bite_soaks_assigns_soakers_to_the_nearest_pool() -> None:
    t0 = 100_000
    marks = [_sb_mark(1, t0), _sb_mark(2, t0 + 200), _sb_mark(3, t0 + 400)]
    damage_taken = [
        *_sb_leech_run(1, 0.0, t0, 10),
        *_sb_leech_run(2, 1000.0, t0, 10),
        *_sb_leech_run(3, 2000.0, t0, 10),
        *_sb_leech_run(4, 120.0, t0, 8),  # hugs Ann's pool
        *_sb_leech_run(5, 1080.0, t0, 8),  # hugs Bea's pool
        *_sb_leech_run(6, 2050.0, t0, 8),  # hugs Cal's pool
    ]
    deaths_by_player = {"Hal": {"timestamp_ms": t0 - 5_000}}
    occ = serpents_bite_soaks(
        [_sb_cast(t0 - 1_000)],
        marks,
        damage_taken,
        deaths_by_player,
        SERPENTS_BITE_ACTOR_LOOKUP,
        SERPENTS_BITE_ROSTER,
    )
    assert len(occ) == 1
    entry = occ[0]
    assert entry["occurrence"] == 1
    assert entry["flagged"] is True
    # circles are in debuff-apply order
    assert [c["target"]["player"] for c in entry["circles"]] == ["Ann", "Bea", "Cal"]
    assert [[s["player"] for s in c["soakers"]] for c in entry["circles"]] == [
        ["Dot"],
        ["Eli"],
        ["Fox"],
    ]
    assert entry["circles"][0]["soakers"][0]["ticks"] == 8
    assert entry["circles"][0]["target_ticks"] == 10
    assert entry["soaker_count"] == 3
    assert [p["player"] for p in entry["not_soaked"]] == ["Gus"]
    assert [p["player"] for p in entry["dead"]] == ["Hal"]
    # full-roster reconciliation
    placed = (
        {c["target"]["player"] for c in entry["circles"]}
        | {s["player"] for c in entry["circles"] for s in c["soakers"]}
        | {p["player"] for p in entry["not_soaked"]}
        | {p["player"] for p in entry["dead"]}
    )
    assert placed == {r["name"] for r in SERPENTS_BITE_ROSTER}


def test_serpents_bite_soaks_pool_is_per_tick_majority_and_keeps_stray_ticks() -> None:
    t0 = 100_000
    marks = [_sb_mark(1, t0), _sb_mark(2, t0 + 200), _sb_mark(3, t0 + 400)]
    # Dot takes 6 ticks in Ann's pool, then wanders and takes 2 in Cal's pool.
    dot_ticks = [
        *(_sb_leech(4, t0 + 500 + i * 1000, 50.0) for i in range(6)),
        *(_sb_leech(4, t0 + 6_500 + i * 1000, 1990.0) for i in range(2)),
    ]
    damage_taken = [
        *_sb_leech_run(1, 0.0, t0, 10),
        *_sb_leech_run(2, 1000.0, t0, 10),
        *_sb_leech_run(3, 2000.0, t0, 10),
        *dot_ticks,
    ]
    occ = serpents_bite_soaks(
        [_sb_cast(t0 - 1_000)],
        marks,
        damage_taken,
        {},
        SERPENTS_BITE_ACTOR_LOOKUP,
        SERPENTS_BITE_ROSTER,
    )[0]
    ann_pool, cal_pool = occ["circles"][0], occ["circles"][2]
    assert [s["player"] for s in ann_pool["soakers"]] == ["Dot"]
    assert (
        ann_pool["soakers"][0]["ticks"] == 8
    )  # every tick counted, not just the pool's 6
    assert [s["player"] for s in cal_pool["soakers"]] == []


def test_serpents_bite_soaks_unresolved_position_falls_to_first_pool() -> None:
    t0 = 100_000
    marks = [_sb_mark(1, t0), _sb_mark(2, t0 + 200), _sb_mark(3, t0 + 400)]
    damage_taken = [
        *_sb_leech_run(1, 0.0, t0, 10),
        *_sb_leech_run(2, 1000.0, t0, 10),
        *_sb_leech_run(3, 2000.0, t0, 10),
        *_sb_leech_run(5, None, t0, 5),  # Eli's ticks carry no position
    ]
    occ = serpents_bite_soaks(
        [_sb_cast(t0 - 1_000)],
        marks,
        damage_taken,
        {},
        SERPENTS_BITE_ACTOR_LOOKUP,
        SERPENTS_BITE_ROSTER,
    )[0]
    assert [s["player"] for s in occ["circles"][0]["soakers"]] == ["Eli"]
    assert occ["circles"][0]["soakers"][0]["ticks"] == 5


def test_serpents_bite_soaks_one_entry_per_cast() -> None:
    first, second = 100_000, 180_000
    marks = [
        _sb_mark(1, first),
        _sb_mark(2, first + 200),
        _sb_mark(3, first + 400),
        _sb_mark(4, second),
        _sb_mark(5, second + 200),
        _sb_mark(6, second + 400),
    ]
    damage_taken = [
        *_sb_leech_run(1, 0.0, first, 4),
        *_sb_leech_run(4, 0.0, second, 4),
    ]
    occ = serpents_bite_soaks(
        [_sb_cast(first - 1_000), _sb_cast(second - 1_000)],
        marks,
        damage_taken,
        {},
        SERPENTS_BITE_ACTOR_LOOKUP,
        SERPENTS_BITE_ROSTER,
    )
    assert [e["occurrence"] for e in occ] == [1, 2]
    assert [e["timestamp_ms"] for e in occ] == [first, second]
    assert [c["target"]["player"] for c in occ[1]["circles"]] == ["Dot", "Eli", "Fox"]


GRASPING_FANGS_ACTOR_LOOKUP = {
    1: {"name": "Ann", "class": "Warrior"},
    2: {"name": "Bea", "class": "Priest"},
    3: {"name": "Cal", "class": "Mage"},
    4: {"name": "Dot", "class": "Druid"},
    5: {"name": "Eli", "class": "Rogue"},
    6: {"name": "Fox", "class": "Hunter"},
}
GRASPING_FANGS_ROSTER = [
    {"id": tid, "name": info["name"], "class": info["class"]}
    for tid, info in GRASPING_FANGS_ACTOR_LOOKUP.items()
]


def _gf(target_id: int, ts: int, kind: str) -> dict:
    return {
        "abilityGameID": 1311611,
        "type": kind,
        "targetID": target_id,
        "timestamp": ts,
    }


def _bv_remove(target_id: int, ts: int) -> dict:
    return {
        "abilityGameID": 1311609,
        "type": "removedebuff",
        "targetID": target_id,
        "timestamp": ts,
    }


def test_grasping_fangs_timeline_empty_without_debuff() -> None:
    assert (
        grasping_fangs_timeline([], GRASPING_FANGS_ACTOR_LOOKUP, GRASPING_FANGS_ROSTER)
        == []
    )


def test_grasping_fangs_timeline_two_sides_snaps_and_blight_vein_stacks() -> None:
    debuffs = [
        # Side 1 tethered at spawn, side 2 one second later.
        _gf(1, 100_000, "applydebuff"),
        _gf(2, 100_000, "applydebuff"),
        _gf(3, 100_000, "applydebuff"),
        _gf(4, 101_000, "applydebuff"),
        _gf(5, 101_000, "applydebuff"),
        _gf(6, 101_000, "applydebuff"),
        # Side 2 snaps its three within a Blight Vein window.
        _gf(4, 104_000, "removedebuff"),
        _gf(5, 104_500, "removedebuff"),
        _gf(6, 105_500, "removedebuff"),
        # Blight Vein drops off the whole raid.
        *[_bv_remove(tid, 111_000) for tid in range(1, 7)],
        *[_bv_remove(tid + 10, 111_000) for tid in range(1, 7)],
        # Side 1 snaps after the drop.
        _gf(1, 115_000, "removedebuff"),
        _gf(2, 116_000, "removedebuff"),
        _gf(3, 117_000, "removedebuff"),
        *[_bv_remove(tid, 123_000) for tid in range(1, 7)],
        *[_bv_remove(tid + 10, 123_000) for tid in range(1, 7)],
    ]
    occ = grasping_fangs_timeline(
        debuffs, GRASPING_FANGS_ACTOR_LOOKUP, GRASPING_FANGS_ROSTER
    )
    assert len(occ) == 1
    o = occ[0]
    assert o["sides_known"] is True
    assert o["spawn_timestamp_ms"] == 100_000
    assert o["peak_blight_vein_stack"] == 3
    assert o["snapped"] == 6 and o["tethered"] == 6
    assert [
        (s["label"], s["spawn_offset_ms"], [p["player"] for p in s["players"]])
        for s in o["sides"]
    ] == [
        ("Side 1", 0, ["Ann", "Bea", "Cal"]),
        ("Side 2", 1000, ["Dot", "Eli", "Fox"]),
    ]
    assert [b["number"] for b in o["batches"]] == [1, 2]
    assert [len(b["snaps"]) for b in o["batches"]] == [3, 3]
    snaps = [s for b in o["batches"] for s in b["snaps"]]
    assert [s["blight_vein_stack"] for s in snaps] == [1, 2, 3, 1, 2, 3]
    assert snaps[0]["since_spawn_ms"] == 4_000
    assert snaps[0]["since_prev_snap_ms"] is None
    assert snaps[1]["since_prev_snap_ms"] == 500
    # First snap of the second batch: measured from the drop, not the previous snap.
    first_of_batch_2 = o["batches"][1]["snaps"][0]
    assert first_of_batch_2["since_prev_snap_ms"] is None
    assert first_of_batch_2["since_dot_drop_ms"] == 4_000
    assert o["batches"][0]["drop"]["stack_cleared"] == 3
    assert o["batches"][1]["drop"]["stack_cleared"] == 3


def test_grasping_fangs_timeline_unsplit_when_wardens_cast_together() -> None:
    debuffs = [_gf(tid, 100_000, "applydebuff") for tid in range(1, 7)]
    debuffs += [_gf(tid, 103_000 + tid * 100, "removedebuff") for tid in range(1, 7)]
    o = grasping_fangs_timeline(
        debuffs, GRASPING_FANGS_ACTOR_LOOKUP, GRASPING_FANGS_ROSTER
    )[0]
    assert o["sides_known"] is False
    assert len(o["sides"]) == 1
    assert o["sides"][0]["label"] == "Tethered"
    assert all(s["side"] == "Tethered" for b in o["batches"] for s in b["snaps"])


def test_grasping_fangs_timeline_lists_unsnapped_players() -> None:
    debuffs = [
        _gf(1, 100_000, "applydebuff"),
        _gf(2, 100_000, "applydebuff"),
        _gf(3, 100_000, "applydebuff"),
        _gf(4, 101_000, "applydebuff"),
        _gf(5, 101_000, "applydebuff"),
        _gf(6, 101_000, "applydebuff"),
        _gf(1, 104_000, "removedebuff"),
        _gf(2, 104_500, "removedebuff"),
        _gf(3, 105_000, "removedebuff"),
        _gf(4, 105_500, "removedebuff"),
    ]
    o = grasping_fangs_timeline(
        debuffs, GRASPING_FANGS_ACTOR_LOOKUP, GRASPING_FANGS_ROSTER
    )[0]
    assert o["snapped"] == 4
    assert [p["player"] for p in o["unsnapped"]] == ["Eli", "Fox"]


def test_grasping_fangs_timeline_ignores_small_blight_vein_remove_clusters() -> None:
    # Two isolated Blight Vein removes (deaths, not the raid-wide expiry) must not count as a drop.
    debuffs = [
        _gf(1, 100_000, "applydebuff"),
        _gf(2, 100_000, "applydebuff"),
        _gf(3, 100_000, "applydebuff"),
        _gf(4, 101_000, "applydebuff"),
        _gf(5, 101_000, "applydebuff"),
        _gf(6, 101_000, "applydebuff"),
        _gf(1, 104_000, "removedebuff"),
        _bv_remove(1, 104_100),
        _gf(2, 105_000, "removedebuff"),
        _bv_remove(2, 105_100),
    ]
    o = grasping_fangs_timeline(
        debuffs, GRASPING_FANGS_ACTOR_LOOKUP, GRASPING_FANGS_ROSTER
    )[0]
    assert len(o["batches"]) == 1
    assert o["batches"][0]["drop"] is None
    assert [s["blight_vein_stack"] for s in o["batches"][0]["snaps"]] == [1, 2]


EGG_PICKUP_ACTOR_LOOKUP = {
    1: {"name": "Ann", "class": "Warrior"},
    2: {"name": "Bea", "class": "Priest"},
    3: {"name": "Cal", "class": "Mage"},
    4: {"name": "Dot", "class": "Druid"},
    5: {"name": "Eli", "class": "Rogue"},
    6: {"name": "Fox", "class": "Hunter"},
    7: {"name": "Gil", "class": "Shaman"},
    8: {"name": "Hal", "class": "Monk"},
}
EGG_PICKUP_ROSTER = [
    {"id": tid, "name": info["name"], "class": info["class"]}
    for tid, info in EGG_PICKUP_ACTOR_LOOKUP.items()
]


def _egg_apply(target_id: int, ts: int) -> dict:
    return {
        "targetID": target_id,
        "type": "applydebuff",
        "ability_name": "Malignant Shell",
        "timestamp": ts,
    }


def _egg_remove(target_id: int, ts: int) -> dict:
    return {
        "targetID": target_id,
        "type": "removedebuff",
        "ability_name": "Malignant Shell",
        "timestamp": ts,
    }


def _egg_pos(target_id: int, ts: int, x: float, y: float) -> dict:
    return {"targetID": target_id, "timestamp": ts, "x": x, "y": y}


def _split_egg_positions(ts: int) -> list[dict]:
    """Six carriers at ts, ids 1-3 on the low-x team and ids 4-6 far away on the high-x team."""
    return [_egg_pos(tid, ts + tid, 100 + tid * 10, 500) for tid in (1, 2, 3)] + [
        _egg_pos(tid, ts + tid, 10_000 + tid * 10, 500) for tid in (4, 5, 6)
    ]


def test_ulatek_egg_pickups_empty_without_debuff() -> None:
    assert (
        ulatek_egg_pickups([], [], {}, EGG_PICKUP_ACTOR_LOOKUP, EGG_PICKUP_ROSTER) == []
    )
    assert (
        ulatek_egg_outside_pickups([], [], EGG_PICKUP_ACTOR_LOOKUP, EGG_PICKUP_ROSTER)
        == []
    )


def test_ulatek_egg_pickups_ignores_small_targeted_clusters() -> None:
    # Only three holders: the targeted version of the debuff, not an intermission wave.
    debuffs = [_egg_apply(tid, 100_000 + tid) for tid in (1, 2, 3)]
    assert (
        ulatek_egg_pickups(debuffs, [], {}, EGG_PICKUP_ACTOR_LOOKUP, EGG_PICKUP_ROSTER)
        == []
    )


def test_ulatek_egg_pickups_splits_two_teams() -> None:
    debuffs = [_egg_apply(tid, 100_000 + tid) for tid in range(1, 7)]
    positions = [
        _egg_pos(1, 100_001, 100, 500),
        _egg_pos(2, 100_002, 150, 500),
        _egg_pos(3, 100_003, 200, 500),
        _egg_pos(4, 100_004, 10_000, 500),
        _egg_pos(5, 100_005, 10_050, 500),
        _egg_pos(6, 100_006, 10_100, 500),
        # Two living non-carriers, one on each team, sampled at the median pickup.
        _egg_pos(7, 100_003, 120, 500),
        _egg_pos(8, 100_003, 10_020, 500),
    ]
    occ = ulatek_egg_pickups(
        debuffs, positions, {}, EGG_PICKUP_ACTOR_LOOKUP, EGG_PICKUP_ROSTER
    )
    assert len(occ) == 1
    o = occ[0]
    assert o["occurrence"] == 1
    assert o["helped"] == 6
    assert o["expected"] == 8
    # No team_by_player: lower-coordinate blob is just called Team 1.
    assert [(t["label"], t["team"]) for t in o["teams"]] == [
        ("Team 1 (blue)", 1),
        ("Team 2 (orange)", 2),
    ]
    assert [[c["player"] for c in t["carriers"]] for t in o["teams"]] == [
        ["Ann", "Bea", "Cal"],
        ["Dot", "Eli", "Fox"],
    ]
    assert [[m["player"] for m in t["no_pickup"]] for t in o["teams"]] == [
        ["Gil"],
        ["Hal"],
    ]
    assert o["unplaced"] == []
    assert o["dead"] == []


def test_ulatek_egg_pickups_labels_teams_from_assignment() -> None:
    debuffs = [_egg_apply(tid, 100_000 + tid) for tid in range(1, 7)]
    # The raid-wide assignment says the low-x blob (Ann/Bea/Cal) is Team 2.
    team_by_player = {
        "Ann": "Team 2",
        "Bea": "Team 2",
        "Cal": "Team 2",
        "Dot": "Team 1",
        "Eli": "Team 1",
        "Fox": "Team 1",
    }
    o = ulatek_egg_pickups(
        debuffs,
        _split_egg_positions(100_000),
        {},
        EGG_PICKUP_ACTOR_LOOKUP,
        EGG_PICKUP_ROSTER,
        team_by_player=team_by_player,
    )[0]
    # Teams ordered Team 1 then Team 2 regardless of position.
    assert [t["label"] for t in o["teams"]] == ["Team 1 (blue)", "Team 2 (orange)"]
    assert [[c["player"] for c in t["carriers"]] for t in o["teams"]] == [
        ["Dot", "Eli", "Fox"],
        ["Ann", "Bea", "Cal"],
    ]


def test_ulatek_egg_pickups_skips_wave_that_does_not_split() -> None:
    # Enough holders, but one milling group -- not the intermission.
    debuffs = [_egg_apply(tid, 100_000 + tid) for tid in range(1, 7)]
    positions = [
        _egg_pos(tid, 100_000 + tid, 100 + tid * 20, 500) for tid in range(1, 7)
    ]
    assert (
        ulatek_egg_pickups(
            debuffs, positions, {}, EGG_PICKUP_ACTOR_LOOKUP, EGG_PICKUP_ROSTER
        )
        == []
    )


def test_ulatek_egg_pickups_counts_pickups_and_deposits() -> None:
    debuffs = [_egg_apply(tid, 100_000 + tid) for tid in range(1, 7)]
    debuffs += [_egg_remove(tid, 100_020 + tid) for tid in range(1, 7)]
    # Ann carries a second egg and deposits it too; Bea carries a second but never deposits it.
    debuffs += [
        _egg_apply(1, 100_030),
        _egg_remove(1, 100_040),
        _egg_apply(2, 100_030),
    ]
    o = ulatek_egg_pickups(
        debuffs,
        _split_egg_positions(100_000),
        {},
        EGG_PICKUP_ACTOR_LOOKUP,
        EGG_PICKUP_ROSTER,
    )[0]
    carriers = {c["player"]: c for t in o["teams"] for c in t["carriers"]}
    assert (carriers["Ann"]["pickups"], carriers["Ann"]["deposits"]) == (2, 2)
    assert (carriers["Bea"]["pickups"], carriers["Bea"]["deposits"]) == (2, 1)
    assert (carriers["Cal"]["pickups"], carriers["Cal"]["deposits"]) == (1, 1)
    # Sorted most-pickups-first within a team.
    assert [c["player"] for c in o["teams"][0]["carriers"]] == ["Ann", "Bea", "Cal"]


def test_ulatek_egg_pickups_separates_waves_by_gap() -> None:
    debuffs = [_egg_apply(tid, 100_000 + tid) for tid in range(1, 7)]
    debuffs += [_egg_apply(tid, 400_000 + tid) for tid in range(1, 7)]
    positions = _split_egg_positions(100_000) + _split_egg_positions(400_000)
    occ = ulatek_egg_pickups(
        debuffs, positions, {}, EGG_PICKUP_ACTOR_LOOKUP, EGG_PICKUP_ROSTER
    )
    assert [o["occurrence"] for o in occ] == [1, 2]
    assert occ[0]["start_timestamp_ms"] == 100_001
    assert occ[1]["start_timestamp_ms"] == 400_001


def test_ulatek_egg_pickups_reports_dead_and_unplaced() -> None:
    debuffs = [_egg_apply(tid, 100_000 + tid) for tid in range(1, 7)]
    # Gil is alive but never sampled; Hal died before the intermission started.
    deaths = {"Hal": {"timestamp_ms": 99_000}}
    o = ulatek_egg_pickups(
        debuffs,
        _split_egg_positions(100_000),
        deaths,
        EGG_PICKUP_ACTOR_LOOKUP,
        EGG_PICKUP_ROSTER,
    )[0]
    assert [p["player"] for p in o["unplaced"]] == ["Gil"]
    assert o["unplaced"][0]["picked_up"] is False
    assert [p["player"] for p in o["dead"]] == ["Hal"]
    assert o["expected"] == 7


def test_ulatek_egg_outside_pickups_excludes_the_intermission() -> None:
    debuffs = [
        # Targeted pickups well before the intermission: Ann grabs two, Bea one.
        _egg_apply(1, 10_000),
        _egg_remove(1, 20_000),
        _egg_apply(1, 30_000),
        _egg_remove(1, 40_000),
        _egg_apply(2, 10_000),
        _egg_remove(2, 20_000),
    ]
    # The intermission wave later -- its carriers must not count as "outside".
    debuffs += [_egg_apply(tid, 200_000 + tid) for tid in range(1, 7)]
    debuffs += [_egg_remove(tid, 200_020 + tid) for tid in range(1, 7)]
    intermissions = ulatek_egg_pickups(
        debuffs,
        _split_egg_positions(200_000),
        {},
        EGG_PICKUP_ACTOR_LOOKUP,
        EGG_PICKUP_ROSTER,
    )
    assert len(intermissions) == 1
    outside = ulatek_egg_outside_pickups(
        debuffs, intermissions, EGG_PICKUP_ACTOR_LOOKUP, EGG_PICKUP_ROSTER
    )
    # Roster-complete: every raider listed, zeros last.
    assert len(outside) == len(EGG_PICKUP_ROSTER)
    by_name = {o["player"]: (o["pickups"], o["deposits"]) for o in outside}
    assert by_name["Ann"] == (2, 2)
    assert by_name["Bea"] == (1, 1)
    assert by_name["Cal"] == (0, 0)
    assert [o["player"] for o in outside[:2]] == ["Ann", "Bea"]


def test_ulatek_egg_outside_pickups_counts_non_split_mass_waves() -> None:
    # A six-holder wave that never blob-splits isn't the intermission, so its pickups count
    # as outside.
    debuffs = [_egg_apply(tid, 100_000 + tid) for tid in range(1, 7)]
    debuffs += [_egg_remove(tid, 100_020 + tid) for tid in range(1, 7)]
    flat = [_egg_pos(tid, 100_000 + tid, 100 + tid * 20, 500) for tid in range(1, 7)]
    intermissions = ulatek_egg_pickups(
        debuffs, flat, {}, EGG_PICKUP_ACTOR_LOOKUP, EGG_PICKUP_ROSTER
    )
    assert intermissions == []
    outside = ulatek_egg_outside_pickups(
        debuffs, intermissions, EGG_PICKUP_ACTOR_LOOKUP, EGG_PICKUP_ROSTER
    )
    by_name = {o["player"]: o["pickups"] for o in outside}
    assert by_name == {
        "Ann": 1,
        "Bea": 1,
        "Cal": 1,
        "Dot": 1,
        "Eli": 1,
        "Fox": 1,
        "Gil": 0,
        "Hal": 0,
    }


def _tether_break_debuffs(first_ids: list[int], later_ids: list[int]) -> list[dict]:
    """Grasping Fangs applies for two Warden groups, `first_ids` breaking well before
    `later_ids`."""
    evs = [_gf(tid, 100_000, "applydebuff") for tid in first_ids]
    evs += [_gf(tid, 101_000, "applydebuff") for tid in later_ids]
    evs += [
        _gf(tid, 104_000 + i * 500, "removedebuff") for i, tid in enumerate(first_ids)
    ]
    evs += [
        _gf(tid, 120_000 + i * 500, "removedebuff") for i, tid in enumerate(later_ids)
    ]
    return evs


def test_ulatek_team_assignment_roster_from_split_oriented_by_tethers() -> None:
    # Intermission split: ids 1-3 one blob, 4-6 the other. Tethers: {Dot,Eli,Fox} break first.
    debuffs = [_egg_apply(tid, 200_000 + tid) for tid in range(1, 7)]
    debuffs += _tether_break_debuffs([4, 5, 6], [1, 2, 3])  # Dot/Eli/Fox break first
    positions = [
        _egg_pos(tid, 200_000 + tid, 100 + tid * 10, 500) for tid in (1, 2, 3)
    ] + [_egg_pos(tid, 200_000 + tid, 10_000 + tid * 10, 500) for tid in (4, 5, 6)]
    teams = ulatek_team_assignment(
        debuffs, positions, [], {}, EGG_PICKUP_ACTOR_LOOKUP, EGG_PICKUP_ROSTER
    )
    # Roster from the split (both blobs); Team 1 = the blob whose players broke tethers first.
    assert teams == {
        "Dot": "Team 1",
        "Eli": "Team 1",
        "Fox": "Team 1",
        "Ann": "Team 2",
        "Bea": "Team 2",
        "Cal": "Team 2",
    }


def test_ulatek_team_assignment_orients_split_by_first_slam_without_tethers() -> None:
    debuffs = [_egg_apply(tid, 200_000 + tid) for tid in range(1, 7)]
    boss_casts = [_coil_slam(10_000), _coil_slam(13_000)]
    # No tethers. Dot/Eli/Fox soaked the first slam -> their blob is Team 1.
    debuffs += [_soul_constrictor(tid, 10_050) for tid in (4, 5, 6)]
    debuffs += [_soul_constrictor(tid, 13_050) for tid in (1, 2, 3)]
    positions = [
        _egg_pos(tid, 200_000 + tid, 100 + tid * 10, 500) for tid in (1, 2, 3)
    ] + [_egg_pos(tid, 200_000 + tid, 10_000 + tid * 10, 500) for tid in (4, 5, 6)]
    teams = ulatek_team_assignment(
        debuffs, positions, boss_casts, {}, EGG_PICKUP_ACTOR_LOOKUP, EGG_PICKUP_ROSTER
    )
    assert teams["Dot"] == "Team 1"
    assert teams["Ann"] == "Team 2"


def test_ulatek_team_assignment_falls_back_to_spectral_coils_without_intermission() -> (
    None
):
    boss_casts = [_coil_slam(10_000), _coil_slam(13_000)]
    debuffs = [
        _soul_constrictor(1, 10_050),  # Ann first slam -> Team 1
        _soul_constrictor(2, 10_050),  # Bea first slam -> Team 1
        _soul_constrictor(3, 13_050),  # Cal second slam -> Team 2
        _soul_constrictor(4, 13_050),  # Dot second slam -> Team 2
    ]
    teams = ulatek_team_assignment(
        debuffs,
        [],
        boss_casts,
        {},
        SPECTRAL_COILS_ACTOR_LOOKUP,
        SPECTRAL_COILS_ROSTER_4,
    )
    assert teams == {
        "Ann": "Team 1",
        "Bea": "Team 1",
        "Cal": "Team 2",
        "Dot": "Team 2",
    }


def test_ulatek_team_assignment_empty_without_any_signal() -> None:
    assert (
        ulatek_team_assignment(
            [], [], [], {}, GRASPING_FANGS_ACTOR_LOOKUP, GRASPING_FANGS_ROSTER
        )
        == {}
    )


def test_grasping_fangs_timeline_labels_sides_as_teams() -> None:
    debuffs = [
        _gf(1, 100_000, "applydebuff"),
        _gf(2, 100_000, "applydebuff"),
        _gf(3, 100_000, "applydebuff"),
        _gf(4, 101_000, "applydebuff"),
        _gf(5, 101_000, "applydebuff"),
        _gf(6, 101_000, "applydebuff"),
        _gf(1, 104_000, "removedebuff"),
        _gf(2, 104_500, "removedebuff"),
        _gf(3, 105_000, "removedebuff"),
        _gf(4, 106_000, "removedebuff"),
        _gf(5, 106_500, "removedebuff"),
        _gf(6, 107_000, "removedebuff"),
    ]
    team_by_player = {
        "Dot": "Team 1",
        "Eli": "Team 1",
        "Fox": "Team 1",
        "Ann": "Team 2",
        "Bea": "Team 2",
        "Cal": "Team 2",
    }
    o = grasping_fangs_timeline(
        debuffs,
        GRASPING_FANGS_ACTOR_LOOKUP,
        GRASPING_FANGS_ROSTER,
        team_by_player=team_by_player,
    )[0]
    assert [(s["label"], [p["player"] for p in s["players"]]) for s in o["sides"]] == [
        ("Team 1 (blue)", ["Dot", "Eli", "Fox"]),
        ("Team 2 (orange)", ["Ann", "Bea", "Cal"]),
    ]


def test_spectral_coils_soak_pairs_tags_teams() -> None:
    boss_casts = [_coil_slam(10_000), _coil_slam(13_000)]
    debuffs = [
        _soul_constrictor(1, 10_050),
        _soul_constrictor(2, 10_050),
        _soul_constrictor(3, 13_050),
        _soul_constrictor(4, 13_050),
    ]
    team_by_player = {
        "Ann": "Team 1",
        "Bea": "Team 1",
        "Cal": "Team 2",
        "Dot": "Team 2",
    }
    pair = spectral_coils_soak_pairs(
        boss_casts,
        debuffs,
        {},
        SPECTRAL_COILS_ACTOR_LOOKUP,
        SPECTRAL_COILS_ROSTER_4,
        team_by_player=team_by_player,
    )[0]
    assert pair["first_slam_team"] == "Team 1 (blue)"
    assert pair["second_slam_team"] == "Team 2 (orange)"
    assert [(p["player"], p["team"]) for p in pair["soaked_first"]] == [
        ("Ann", "Team 1 (blue)"),
        ("Bea", "Team 1 (blue)"),
    ]


def test_ulatek_team_assignment_tether_order_wins_over_first_slam() -> None:
    # Split blob {Dot,Eli,Fox} soaked the FIRST slam, but {Ann,Bea,Cal} break tethers first,
    # so the Ann/Bea/Cal blob is Team 1 -- tethers decide the orientation, not the slam.
    debuffs = [_egg_apply(tid, 200_000 + tid) for tid in range(1, 7)]
    boss_casts = [_coil_slam(10_000), _coil_slam(13_000)]
    debuffs += [_soul_constrictor(tid, 10_050) for tid in (4, 5, 6)]
    debuffs += [_soul_constrictor(tid, 13_050) for tid in (1, 2, 3)]
    debuffs += _tether_break_debuffs([1, 2, 3], [4, 5, 6])
    positions = [
        _egg_pos(tid, 200_000 + tid, 100 + tid * 10, 500) for tid in (1, 2, 3)
    ] + [_egg_pos(tid, 200_000 + tid, 10_000 + tid * 10, 500) for tid in (4, 5, 6)]
    teams = ulatek_team_assignment(
        debuffs, positions, boss_casts, {}, EGG_PICKUP_ACTOR_LOOKUP, EGG_PICKUP_ROSTER
    )
    assert teams["Ann"] == "Team 1"
    assert teams["Dot"] == "Team 2"


ENTOMBED_ACTORS = [
    {"id": i, "name": n, "subType": "Priest"}
    for i, n in enumerate(["Al", "Bo", "Cy", "Di", "Ed", "Fi", "Gu", "Ha"], start=1)
]
ENTOMBED_ACTOR_LOOKUP = build_actor_lookup(ENTOMBED_ACTORS)
ENTOMBED_ROSTER = [
    {"id": a["id"], "name": a["name"], "class": "Priest"} for a in ENTOMBED_ACTORS
]
_NO_SIDES = {"left_players": [], "right_players": []}

_MARK_ACID = 1284500
_MARK_BLOOD = 1284506
_TOXIC_DROPLETS = 1284451
_MIASMA_MARK = 1288260
_MIASMA_HIT = 1288282


def _e_mark(target_id: int, ts: int, acid: bool, type_: str = "applydebuff") -> dict:
    return {
        "timestamp": ts,
        "targetID": target_id,
        "abilityGameID": _MARK_ACID if acid else _MARK_BLOOD,
        "type": type_,
    }


def _e_droplet(target_id: int, ts: int) -> dict:
    return {
        "timestamp": ts,
        "targetID": target_id,
        "abilityGameID": _TOXIC_DROPLETS,
        "type": "damage",
    }


def _e_miasma_mark(target_id: int, ts: int) -> dict:
    return {
        "timestamp": ts,
        "targetID": target_id,
        "abilityGameID": _MIASMA_MARK,
        "type": "applydebuff",
    }


def _e_miasma_hit(target_id: int, ts: int) -> dict:
    return {
        "timestamp": ts,
        "targetID": target_id,
        "abilityGameID": _MIASMA_HIT,
        "type": "damage",
    }


def _e_start_marks() -> list[dict]:
    # Al/Bo/Cy/Di first get Mark of Acid -> Left; Ed/Fi/Gu/Ha get Mark of Blood -> Right.
    return [_e_mark(i, 5_000, acid=True) for i in (1, 2, 3, 4)] + [
        _e_mark(i, 5_000, acid=False) for i in (5, 6, 7, 8)
    ]


def test_entombed_sides_empty_for_non_matching_boss() -> None:
    assert (
        entombed_sentinels_sides([], ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
        == _NO_SIDES
    )


def test_entombed_sides_frozen_from_first_mark_despite_later_swap() -> None:
    # After the intermission the Sentinels swap, so the marks swap too -- but the raid holds
    # its ground, so a player's side must stay as their first Mark.
    debuffs = (
        _e_start_marks()
        + [_e_mark(i, 72_000, acid=False) for i in (1, 2, 3, 4)]
        + [_e_mark(i, 72_000, acid=True) for i in (5, 6, 7, 8)]
    )
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    assert sides["left_players"] == ["Al", "Bo", "Cy", "Di"]
    assert sides["right_players"] == ["Ed", "Fi", "Gu", "Ha"]


def test_entombed_sides_vote_survives_a_stray_first_wrong_mark() -> None:
    # Al spawns on the wrong side, eats one Mark of Blood tick, then flies across and racks up
    # Acid stacks. The majority of his opening Marks is Acid, so he's Left despite the first one.
    debuffs = [
        _e_mark(1, 5_000, acid=False),
        _e_mark(1, 6_000, acid=True, type_="applydebuffstack"),
        _e_mark(1, 7_000, acid=True, type_="applydebuffstack"),
        _e_mark(1, 8_000, acid=True, type_="applydebuffstack"),
        _e_mark(2, 5_000, acid=False),
    ]
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    assert sides["left_players"] == ["Al"]
    assert sides["right_players"] == ["Bo"]


def test_entombed_green_circle_soaks_empty_without_sides() -> None:
    assert (
        entombed_sentinels_green_circle_soaks(
            [_e_droplet(1, 1)], _NO_SIDES, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
        )
        == []
    )


def test_entombed_green_circle_soaks_empty_when_nobody_soaked() -> None:
    sides = entombed_sentinels_sides(
        _e_start_marks(), ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    assert (
        entombed_sentinels_green_circle_soaks(
            [], sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
        )
        == []
    )


def test_entombed_green_circle_soaks_lists_whole_side_with_red_zeros() -> None:
    sides = entombed_sentinels_sides(
        _e_start_marks(), ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    damage = [
        _e_droplet(1, 10_000),
        _e_droplet(1, 11_000),
        _e_droplet(1, 90_000),
        _e_droplet(5, 12_000),
    ]
    soaks = entombed_sentinels_green_circle_soaks(
        damage, sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    # Every Left and Right player is present, sorted by soak count then name.
    assert {p["player"] for p in soaks} == {
        "Al",
        "Bo",
        "Cy",
        "Di",
        "Ed",
        "Fi",
        "Gu",
        "Ha",
    }
    assert soaks[0] == {"player": "Al", "class": "Priest", "side": "Left", "soaked": 3}
    assert soaks[1] == {"player": "Ed", "class": "Priest", "side": "Right", "soaked": 1}
    zeros = [p for p in soaks if p["soaked"] == 0]
    assert [p["player"] for p in zeros] == ["Bo", "Cy", "Di", "Fi", "Gu", "Ha"]
    assert {p["side"] for p in zeros} == {"Left", "Right"}


def test_entombed_big_soaks_empty_without_marks() -> None:
    assert (
        entombed_sentinels_big_soaks(
            [], [], _NO_SIDES, {}, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
        )
        == []
    )


def test_entombed_big_soaks_reconciles_fixed_side_to_soaked_missed_dead() -> None:
    debuffs = _e_start_marks() + [_e_miasma_mark(5, 20_000)]
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    # Right side is Ed/Fi/Gu/Ha. Ed+Fi soak the hit, Gu is dead, Ha whiffs it.
    damage = [_e_miasma_hit(5, 28_000), _e_miasma_hit(6, 28_100)]
    soaks = entombed_sentinels_big_soaks(
        debuffs,
        damage,
        sides,
        {"Gu": {"timestamp_ms": 25_000}},
        ENTOMBED_ACTOR_LOOKUP,
        ENTOMBED_ROSTER,
    )
    assert len(soaks) == 1
    occ = soaks[0]
    assert occ["occurrence"] == 1
    assert occ["marked_player"] == "Ed"
    assert occ["side_label"] == "Right"
    assert occ["complete"] is True
    assert [p["player"] for p in occ["soaked"]] == ["Ed", "Fi"]
    assert [p["player"] for p in occ["missed"]] == ["Ha"]
    assert [p["player"] for p in occ["dead"]] == ["Gu"]
    assert len(occ["soaked"]) + len(occ["missed"]) + len(occ["dead"]) == 4


def test_entombed_big_soaks_side_follows_the_marked_player_not_a_fixed_side() -> None:
    # One occurrence marks a Left player, the next a Right player: the expected side and label
    # follow the mark, while Left/Right membership itself never swaps.
    debuffs = _e_start_marks() + [
        _e_miasma_mark(1, 20_000),
        _e_miasma_mark(5, 90_000),
    ]
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    damage = [_e_miasma_hit(i, 28_000) for i in (1, 2, 3, 4)] + [
        _e_miasma_hit(i, 98_000) for i in (5, 6, 7, 8)
    ]
    soaks = entombed_sentinels_big_soaks(
        debuffs, damage, sides, {}, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    assert [o["side_label"] for o in soaks] == ["Left", "Right"]
    assert [p["player"] for p in soaks[0]["soaked"]] == ["Al", "Bo", "Cy", "Di"]
    assert soaks[0]["missed"] == []
    assert [p["player"] for p in soaks[1]["soaked"]] == ["Ed", "Fi", "Gu", "Ha"]
    assert soaks[1]["missed"] == []


def test_entombed_big_soaks_incomplete_when_no_hit_follows() -> None:
    debuffs = _e_start_marks() + [_e_miasma_mark(5, 20_000)]
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    occ = entombed_sentinels_big_soaks(
        debuffs, [], sides, {}, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )[0]
    assert occ["complete"] is False
    assert occ["missed"] == []


def _e_vitriolic_stasis_removed(ts: int) -> dict:
    return {
        "timestamp": ts,
        "ability_name": "Vitriolic Stasis",
        "type": "removebuff",
        "sourceID": 999,
    }


def test_entombed_mark_violations_empty_without_sides() -> None:
    assert (
        entombed_sentinels_mark_violations(
            [], [], _NO_SIDES, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
        )
        == []
    )


def test_entombed_mark_violations_none_when_marks_stay_correct() -> None:
    debuffs = _e_start_marks() + [_e_mark(1, 60_000, acid=True)]
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    assert (
        entombed_sentinels_mark_violations(
            debuffs, [], sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
        )
        == []
    )


def test_entombed_mark_violations_flags_wrong_side_mark_with_no_swap() -> None:
    # Al is Left (first Mark of Acid). Getting Mark of Blood later with no intermission swap in
    # between is a real mistake -- Left never legitimately owes Blood until the Sentinels swap.
    debuffs = _e_start_marks() + [_e_mark(1, 60_000, acid=False)]
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    violations = entombed_sentinels_mark_violations(
        debuffs, [], sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    assert len(violations) == 1
    v = violations[0]
    assert v["player"] == "Al"
    assert v["side"] == "Left"
    assert v["wrong_stacks"] == 1
    assert len(v["streaks"]) == 1
    s = v["streaks"][0]
    assert s["ability_id"] == _MARK_BLOOD
    assert s["ability_short"] == "blood"
    assert s["expected_ability_id"] == _MARK_ACID
    assert s["expected_short"] == "acid"
    assert s["timestamp_ms"] == 60_000
    assert s["count"] == 1
    assert s["gains"] == [{"timestamp_ms": 60_000, "also_correct": False}]


def test_entombed_mark_violations_grace_period_excuses_stray_mark_right_after_swap() -> (
    None
):
    # After the swap at 100s, Left owes Mark of Blood -- but the correct-side Mark reapplying
    # across the whole raid isn't instant, so a stray old (Acid) Mark landing just after the
    # swap is excused rather than flagged.
    boss_casts = [_e_vitriolic_stasis_removed(100_000)]
    debuffs = _e_start_marks() + [_e_mark(1, 100_500, acid=True)]
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    assert (
        entombed_sentinels_mark_violations(
            debuffs, boss_casts, sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
        )
        == []
    )


def test_entombed_mark_violations_flags_wrong_mark_after_grace_period() -> None:
    boss_casts = [_e_vitriolic_stasis_removed(100_000)]
    debuffs = _e_start_marks() + [_e_mark(1, 125_000, acid=True)]
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    violations = entombed_sentinels_mark_violations(
        debuffs, boss_casts, sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    assert len(violations) == 1
    assert violations[0]["streaks"][0]["ability_id"] == _MARK_ACID
    assert violations[0]["streaks"][0]["expected_ability_id"] == _MARK_BLOOD


def test_entombed_mark_violations_correct_mark_after_swap_not_flagged() -> None:
    boss_casts = [_e_vitriolic_stasis_removed(100_000)]
    debuffs = _e_start_marks() + [_e_mark(1, 125_000, acid=False)]
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    assert (
        entombed_sentinels_mark_violations(
            debuffs, boss_casts, sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
        )
        == []
    )


def test_entombed_mark_violations_merges_consecutive_gains_into_one_streak() -> None:
    debuffs = _e_start_marks() + [
        _e_mark(1, 60_000, acid=False),
        _e_mark(1, 65_000, acid=False),
        _e_mark(1, 90_000, acid=False),
    ]
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    violations = entombed_sentinels_mark_violations(
        debuffs, [], sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    assert len(violations) == 1
    p = violations[0]
    assert p["player"] == "Al"
    assert p["wrong_stacks"] == 3
    streaks = p["streaks"]
    assert len(streaks) == 2
    assert streaks[0]["timestamp_ms"] == 60_000
    assert streaks[0]["last_timestamp_ms"] == 65_000
    assert [g["timestamp_ms"] for g in streaks[0]["gains"]] == [60_000, 65_000]
    assert streaks[0]["count"] == 2
    assert streaks[1]["timestamp_ms"] == 90_000
    assert [g["timestamp_ms"] for g in streaks[1]["gains"]] == [90_000]
    assert streaks[1]["count"] == 1


def test_entombed_mark_violations_counts_stack_gains_not_just_first_apply() -> None:
    # Al is Left (owes Mark of Acid). A wrong Mark of Blood arrives as one applydebuff then
    # keeps ticking up as applydebuffstack -- every stack is a wrong stack, and WCL's redundant
    # same-millisecond refreshdebuff must not double-count.
    debuffs = _e_start_marks() + [
        {
            "timestamp": 60_000,
            "targetID": 1,
            "abilityGameID": _MARK_BLOOD,
            "type": "applydebuff",
        },
        {
            "timestamp": 62_000,
            "targetID": 1,
            "abilityGameID": _MARK_BLOOD,
            "type": "applydebuffstack",
        },
        {
            "timestamp": 62_000,
            "targetID": 1,
            "abilityGameID": _MARK_BLOOD,
            "type": "refreshdebuff",
        },
        {
            "timestamp": 64_000,
            "targetID": 1,
            "abilityGameID": _MARK_BLOOD,
            "type": "applydebuffstack",
        },
    ]
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    violations = entombed_sentinels_mark_violations(
        debuffs, [], sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    assert len(violations) == 1
    p = violations[0]
    assert p["wrong_stacks"] == 3
    assert [g["timestamp_ms"] for g in p["streaks"][0]["gains"]] == [
        60_000,
        62_000,
        64_000,
    ]


def test_entombed_mark_violations_gain_marks_also_correct_when_owed_mark_gained_too() -> (
    None
):
    # Al is Left (owes Mark of Acid). At 60s Al gains a wrong Mark of Blood while also picking
    # up their owed Mark of Acid (clipped the wrong Sentinel from inside their own). At 70s only
    # the wrong Mark of Blood lands.
    debuffs = _e_start_marks() + [
        _e_mark(1, 60_000, acid=False),
        _e_mark(1, 60_050, acid=True),
        _e_mark(1, 70_000, acid=False),
    ]
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    violations = entombed_sentinels_mark_violations(
        debuffs, [], sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    gains = violations[0]["streaks"][0]["gains"]
    assert gains == [
        {"timestamp_ms": 60_000, "also_correct": True},
        {"timestamp_ms": 70_000, "also_correct": False},
    ]


def test_entombed_mark_violations_ordered_by_wrong_stacks_desc() -> None:
    # Bo (Left) gains one wrong Mark; Al (Left) gains three. Al must sort ahead of Bo.
    debuffs = _e_start_marks() + [
        _e_mark(2, 60_000, acid=False),
        _e_mark(1, 60_000, acid=False),
        _e_mark(1, 61_000, acid=False),
        _e_mark(1, 62_000, acid=False),
    ]
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    violations = entombed_sentinels_mark_violations(
        debuffs, [], sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    assert [(v["player"], v["wrong_stacks"]) for v in violations] == [
        ("Al", 3),
        ("Bo", 1),
    ]


def test_entombed_mark_extensions_empty_without_sides() -> None:
    assert (
        entombed_sentinels_mark_extensions(
            [], [], _NO_SIDES, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
        )
        == []
    )


def test_entombed_mark_extensions_empty_without_a_swap() -> None:
    debuffs = _e_start_marks() + [
        _e_mark(1, 90_000, acid=True),
        _e_mark(1, 95_000, acid=True),
    ]
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    assert (
        entombed_sentinels_mark_extensions(
            debuffs, [], sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
        )
        == []
    )


def _e_stack(target_id: int, ts: int, acid: bool, stack: int) -> dict:
    # A reapplied stack on a still-present Mark (WCL applydebuffstack), not a fresh application.
    # `stack` is WCL's own resulting-count field, which the analysis reads rather than tallying.
    return _e_mark(target_id, ts, acid, type_="applydebuffstack") | {"stack": stack}


def test_entombed_mark_extensions_flags_old_mark_carried_past_the_swap() -> None:
    # Al is Left (owes Mark of Acid, first applied at 5s). The Acid stack keeps climbing on
    # reapplied stacks through the swap at 100s (90s/95s before, 104s/109s after) with no
    # removedebuff and no fresh applydebuff -- the count carried over instead of resetting to one.
    boss_casts = [_e_vitriolic_stasis_removed(100_000)]
    debuffs = _e_start_marks() + [
        _e_stack(1, 90_000, acid=True, stack=2),
        _e_stack(1, 95_000, acid=True, stack=3),
        _e_stack(1, 104_000, acid=True, stack=4),
        _e_stack(1, 109_000, acid=True, stack=5),
    ]
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    extensions = entombed_sentinels_mark_extensions(
        debuffs, boss_casts, sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    assert len(extensions) == 1
    p = extensions[0]
    assert p["player"] == "Al"
    assert p["side"] == "Left"
    assert p["peak_carried_stack"] == 5
    assert p["extension_gains"] == 2
    assert len(p["intermissions"]) == 1
    i = p["intermissions"][0]
    assert i["occurrence"] == 1
    assert i["ability_id"] == _MARK_ACID
    assert i["ability_short"] == "acid"
    assert i["timestamp_ms"] == 104_000
    assert i["last_timestamp_ms"] == 109_000
    assert i["count"] == 2
    assert i["peak_stack"] == 5


def test_entombed_mark_extensions_not_flagged_when_old_mark_dropped_off() -> None:
    # The old Acid Mark logs a removedebuff during the intermission, so the post-swap Acid gains
    # start a fresh run from one stack -- an ordinary violation, not an extension.
    boss_casts = [_e_vitriolic_stasis_removed(100_000)]
    debuffs = _e_start_marks() + [
        _e_stack(1, 90_000, acid=True, stack=2),
        _e_stack(1, 95_000, acid=True, stack=3),
        _e_mark(1, 101_000, acid=True, type_="removedebuff"),
        _e_mark(1, 106_000, acid=True),
        _e_stack(1, 111_000, acid=True, stack=2),
    ]
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    assert (
        entombed_sentinels_mark_extensions(
            debuffs, boss_casts, sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
        )
        == []
    )


def test_entombed_mark_extensions_not_flagged_on_a_fresh_application_after_the_swap() -> (
    None
):
    # No removedebuff logged, but the first post-swap Acid event is a fresh applydebuff (the Mark
    # went absent then back to one stack), so it is an ordinary violation, not an extension.
    boss_casts = [_e_vitriolic_stasis_removed(100_000)]
    debuffs = _e_start_marks() + [
        _e_stack(1, 90_000, acid=True, stack=2),
        _e_stack(1, 95_000, acid=True, stack=3),
        _e_mark(1, 104_000, acid=True),
        _e_stack(1, 109_000, acid=True, stack=2),
    ]
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    assert (
        entombed_sentinels_mark_extensions(
            debuffs, boss_casts, sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
        )
        == []
    )


def test_entombed_mark_extensions_not_flagged_without_a_gain_after_the_swap() -> None:
    boss_casts = [_e_vitriolic_stasis_removed(100_000)]
    debuffs = _e_start_marks() + [
        _e_stack(1, 90_000, acid=True, stack=2),
        _e_stack(1, 95_000, acid=True, stack=3),
    ]
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    assert (
        entombed_sentinels_mark_extensions(
            debuffs, boss_casts, sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
        )
        == []
    )


def test_entombed_mark_extensions_flags_both_marks_across_two_swaps() -> None:
    # swap 1 at 100s: Left flips to owing Blood, so a live Acid run carried past it is flagged.
    # swap 2 at 200s: Left flips back to owing Acid; the Blood the player picked up correctly
    # after swap 1 is now wrong, and carrying it past swap 2 is flagged too. peak_carried_stack
    # is the higher of the two.
    boss_casts = [
        _e_vitriolic_stasis_removed(100_000),
        _e_vitriolic_stasis_removed(200_000),
    ]
    debuffs = _e_start_marks() + [
        _e_stack(1, 90_000, acid=True, stack=2),
        _e_stack(1, 95_000, acid=True, stack=3),
        _e_stack(1, 104_000, acid=True, stack=4),
        _e_stack(1, 109_000, acid=True, stack=5),
        _e_mark(1, 195_000, acid=False),
        _e_stack(1, 204_000, acid=False, stack=2),
    ]
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    extensions = entombed_sentinels_mark_extensions(
        debuffs, boss_casts, sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    assert len(extensions) == 1
    p = extensions[0]
    assert p["peak_carried_stack"] == 5
    assert p["extension_gains"] == 3
    assert [
        (i["occurrence"], i["ability_short"], i["peak_stack"])
        for i in p["intermissions"]
    ] == [
        (1, "acid", 5),
        (2, "blood", 2),
    ]


def test_entombed_mark_extensions_ordered_by_peak_carried_stack_desc() -> None:
    # Al carries Acid to five stacks past the swap; Bo carries it to three. Al sorts first.
    boss_casts = [_e_vitriolic_stasis_removed(100_000)]
    debuffs = _e_start_marks() + [
        _e_stack(1, 90_000, acid=True, stack=2),
        _e_stack(1, 95_000, acid=True, stack=3),
        _e_stack(1, 104_000, acid=True, stack=4),
        _e_stack(1, 109_000, acid=True, stack=5),
        _e_stack(2, 95_000, acid=True, stack=2),
        _e_stack(2, 104_000, acid=True, stack=3),
    ]
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    extensions = entombed_sentinels_mark_extensions(
        debuffs, boss_casts, sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    assert [(p["player"], p["peak_carried_stack"]) for p in extensions] == [
        ("Al", 5),
        ("Bo", 3),
    ]


def _e_climb(target_id: int, first_ts: int, acid: bool, to_stack: int) -> list[dict]:
    # applydebuffstack events that take the Mark from 2 up to `to_stack`, 1s apart (the caller
    # supplies the stack-1 applydebuff, e.g. via _e_start_marks). Each carries its resulting
    # stack in WCL's `stack` field.
    return [
        _e_stack(target_id, first_ts + 1_000 * (s - 2), acid=acid, stack=s)
        for s in range(2, to_stack + 1)
    ]


def test_entombed_mark_stack_caps_empty_without_sides() -> None:
    assert (
        entombed_sentinels_mark_stack_caps(
            [], [], _NO_SIDES, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
        )
        == []
    )


def test_entombed_mark_stack_caps_flags_over_the_opener_cap() -> None:
    # Al is Left; their Acid climbs to 12 stacks before any swap. The opener cap is 9, so this
    # is a phase-1 breach of 3, and the section keeps only the single worst breach for the phase.
    debuffs = _e_start_marks() + _e_climb(1, 10_000, acid=True, to_stack=12)
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    caps = entombed_sentinels_mark_stack_caps(
        debuffs, [], sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    assert len(caps) == 1
    p = caps[0]
    assert p["player"] == "Al"
    assert p["side"] == "Left"
    assert p["worst_stack"] == 12
    assert p["worst_over"] == 3
    assert len(p["breaches"]) == 1
    b = p["breaches"][0]
    assert b["phase"] == 1
    assert b["stack"] == 12
    assert b["cap"] == 9
    assert b["over"] == 3
    assert b["ability_short"] == "acid"


def test_entombed_mark_stack_caps_headline_is_the_breach_not_a_legit_later_peak() -> (
    None
):
    # Al goes 10 in the opener (a breach of 1, cap 9) then a clean 17 in phase 2 (cap 17, not a
    # breach). The headline stack must be 10 -- the overstack -- not the legitimate phase-2 17.
    boss_casts = [_e_vitriolic_stasis_removed(100_000)]
    debuffs = (
        _e_start_marks()
        + _e_climb(1, 10_000, acid=True, to_stack=10)
        + [_e_mark(1, 101_000, acid=False)]
        + _e_climb(1, 102_000, acid=False, to_stack=17)
    )
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    caps = entombed_sentinels_mark_stack_caps(
        debuffs, boss_casts, sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    assert len(caps) == 1
    p = caps[0]
    assert p["worst_stack"] == 10
    assert p["worst_over"] == 1
    assert [(b["phase"], b["stack"], b["cap"]) for b in p["breaches"]] == [(1, 10, 9)]


def test_entombed_mark_stack_caps_not_flagged_at_the_cap() -> None:
    # Exactly 9 in the opener is fine -- "over" is strict.
    debuffs = _e_start_marks() + _e_climb(1, 10_000, acid=True, to_stack=9)
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    assert (
        entombed_sentinels_mark_stack_caps(
            debuffs, [], sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
        )
        == []
    )


def test_entombed_mark_stack_caps_uses_17_after_the_first_swap() -> None:
    # 12 Acid stacks in the opener (breach of 3), then after the swap at 100s the player takes a
    # fresh Blood that climbs to 18 -- phase 2 cap is 17, a breach of 1. Both phases listed,
    # worst_over is the higher (3), worst_stack the higher (18).
    boss_casts = [_e_vitriolic_stasis_removed(100_000)]
    debuffs = (
        _e_start_marks()
        + _e_climb(1, 10_000, acid=True, to_stack=12)
        + [_e_mark(1, 101_000, acid=False)]
        + _e_climb(1, 102_000, acid=False, to_stack=18)
    )
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    caps = entombed_sentinels_mark_stack_caps(
        debuffs, boss_casts, sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    assert len(caps) == 1
    p = caps[0]
    assert p["worst_stack"] == 18
    assert p["worst_over"] == 3
    assert [
        (b["phase"], b["ability_short"], b["stack"], b["cap"]) for b in p["breaches"]
    ] == [
        (1, "acid", 12, 9),
        (2, "blood", 18, 17),
    ]


def test_entombed_mark_stack_caps_ordered_by_worst_over_desc() -> None:
    # Al goes 3 over the opener cap, Bo goes 1 over. Al sorts first.
    debuffs = (
        _e_start_marks()
        + _e_climb(1, 10_000, acid=True, to_stack=12)
        + _e_climb(2, 10_000, acid=True, to_stack=10)
    )
    sides = entombed_sentinels_sides(debuffs, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER)
    caps = entombed_sentinels_mark_stack_caps(
        debuffs, [], sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    assert [(p["player"], p["worst_over"]) for p in caps] == [("Al", 3), ("Bo", 1)]


_HELICAL_TOXINS_DEBUFF = 1284590
_HELICAL_TOXINS_DAMAGE = 1284813


def _e_helical_apply(target_id: int, ts: int) -> dict:
    return {
        "timestamp": ts,
        "targetID": target_id,
        "abilityGameID": _HELICAL_TOXINS_DEBUFF,
        "type": "applydebuff",
    }


def _e_helical_remove(target_id: int, ts: int) -> dict:
    return {
        "timestamp": ts,
        "targetID": target_id,
        "abilityGameID": _HELICAL_TOXINS_DEBUFF,
        "type": "removedebuff",
    }


def _e_helical_hit(target_id: int, ts: int, unmit: int) -> dict:
    return {
        "timestamp": ts,
        "targetID": target_id,
        "abilityGameID": _HELICAL_TOXINS_DAMAGE,
        "type": "damage",
        "unmitigatedAmount": unmit,
    }


def test_helical_toxins_numbers_empty_when_no_damage_recorded() -> None:
    debuffs = [_e_helical_apply(1, 10_000), _e_helical_remove(1, 20_000)]
    assert (
        entombed_sentinels_helical_toxins_numbers(
            debuffs, [], {}, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
        )
        == []
    )


def test_helical_toxins_numbers_reads_multiplier_from_smallest_base() -> None:
    # Al got the "1", Bo the "3" (base amount 10_000, so Bo's hit is 3x it).
    debuffs = [
        _e_helical_apply(1, 10_000),
        _e_helical_apply(2, 10_050),
        _e_helical_remove(1, 20_000),
        _e_helical_remove(2, 20_000),
    ]
    damage = [
        _e_helical_hit(1, 12_000, 10_000),
        _e_helical_hit(2, 12_050, 30_000),
    ]
    occs = entombed_sentinels_helical_toxins_numbers(
        debuffs, damage, {}, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    assert len(occs) == 1
    occ = occs[0]
    assert occ["occurrence"] == 1
    assert occ["timestamp_ms"] == 10_000
    assert occ["players"] == [
        {"player": "Al", "class": "Priest", "number": 1},
        {"player": "Bo", "class": "Priest", "number": 3},
    ]
    assert occ["unmatched"] == []


def test_helical_toxins_numbers_splits_into_separate_intermissions() -> None:
    debuffs = [
        _e_helical_apply(1, 10_000),
        _e_helical_remove(1, 20_000),
        _e_helical_apply(1, 150_000),
        _e_helical_remove(1, 160_000),
    ]
    damage = [
        _e_helical_hit(1, 12_000, 20_000),
        _e_helical_hit(1, 152_000, 10_000),
    ]
    occs = entombed_sentinels_helical_toxins_numbers(
        debuffs, damage, {}, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    assert [o["occurrence"] for o in occs] == [1, 2]
    assert occs[0]["players"][0]["number"] == 2
    assert occs[1]["players"][0]["number"] == 1


def test_helical_toxins_numbers_unmatched_when_no_hit_before_removal() -> None:
    # Al's own hit never landed (died first / pull ended), but Bo's did -- enough to still
    # derive a base amount and read Bo's number.
    debuffs = [
        _e_helical_apply(1, 10_000),
        _e_helical_remove(1, 15_000),
        _e_helical_apply(2, 10_050),
        _e_helical_remove(2, 20_000),
    ]
    damage = [_e_helical_hit(2, 12_050, 10_000)]
    occ = entombed_sentinels_helical_toxins_numbers(
        debuffs, damage, {}, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )[0]
    assert occ["players"] == [{"player": "Bo", "class": "Priest", "number": 1}]
    assert occ["unmatched"] == [{"player": "Al", "class": "Priest"}]


def test_helical_toxins_numbers_lists_players_already_dead_before_the_round() -> None:
    # Cy died before this intermission even started, so never got the debuff at all --
    # distinct from Al, who did get it and has a number read normally.
    debuffs = [_e_helical_apply(1, 10_000), _e_helical_remove(1, 15_000)]
    damage = [_e_helical_hit(1, 12_050, 10_000)]
    deaths_by_player = {"Cy": {"timestamp_ms": 9_000}}
    occ = entombed_sentinels_helical_toxins_numbers(
        debuffs, damage, deaths_by_player, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )[0]
    assert occ["players"] == [{"player": "Al", "class": "Priest", "number": 1}]
    assert occ["dead"] == [{"player": "Cy", "class": "Priest"}]
    # A death that happens *after* the round already started doesn't count as "already dead".
    deaths_by_player = {"Cy": {"timestamp_ms": 12_000}}
    occ = entombed_sentinels_helical_toxins_numbers(
        debuffs, damage, deaths_by_player, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )[0]
    assert occ["dead"] == []


def _e_helical_stack(target_id: int, ts: int, stack: int) -> dict:
    return {
        "timestamp": ts,
        "targetID": target_id,
        "abilityGameID": _HELICAL_TOXINS_DEBUFF,
        "type": "applydebuffstack",
        "stack": stack,
    }


def test_helical_toxins_collisions_empty_for_non_matching_boss() -> None:
    assert (
        entombed_sentinels_helical_toxins_collisions(
            [], {}, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
        )
        == []
    )


def test_helical_toxins_collisions_reads_a_resolved_pair() -> None:
    # Al and Bo's numbers summed to 4 -- both drop the debuff on the same tick, no stack ever.
    debuffs = [
        _e_helical_apply(1, 10_000),
        _e_helical_apply(2, 10_050),
        _e_helical_remove(1, 15_000),
        _e_helical_remove(2, 15_000),
    ]
    occs = entombed_sentinels_helical_toxins_collisions(
        debuffs, {}, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    assert len(occs) == 1
    assert occs[0]["stranded"] == []
    assert occs[0]["collisions"] == [
        {
            "timestamp_ms": 15_000,
            "outcome": "resolved",
            "players": [
                {"player": "Al", "class": "Priest"},
                {"player": "Bo", "class": "Priest"},
            ],
            "stack": None,
        }
    ]


def test_helical_toxins_collisions_reads_a_failed_pair_within_a_millisecond() -> None:
    # WCL's own per-event ordering jitter -- confirmed against a real pull -- can log two
    # players' synced events a millisecond apart rather than identically.
    debuffs = [
        _e_helical_apply(1, 10_000),
        _e_helical_apply(2, 10_050),
        _e_helical_stack(1, 20_000, 5),
        _e_helical_stack(2, 20_001, 5),
    ]
    occs = entombed_sentinels_helical_toxins_collisions(
        debuffs, {}, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    assert occs[0]["collisions"] == [
        {
            "timestamp_ms": 20_000,
            "outcome": "failed",
            "players": [
                {"player": "Al", "class": "Priest"},
                {"player": "Bo", "class": "Priest"},
            ],
            "stack": 5,
        }
    ]
    assert occs[0]["stranded"] == []


def test_helical_toxins_collisions_tainted_player_can_taint_someone_else_later() -> (
    None
):
    # Al fails with Bo first, then goes on to fail with Cy too -- both collisions are reported,
    # in order, and Al is never read as resolved.
    debuffs = [
        _e_helical_apply(1, 10_000),
        _e_helical_apply(2, 10_050),
        _e_helical_apply(3, 10_100),
        _e_helical_stack(1, 20_000, 5),
        _e_helical_stack(2, 20_000, 5),
        _e_helical_stack(1, 30_000, 12),
        _e_helical_stack(3, 30_000, 12),
        _e_helical_remove(1, 40_000),
    ]
    occs = entombed_sentinels_helical_toxins_collisions(
        debuffs, {}, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    collisions = occs[0]["collisions"]
    assert [(c["outcome"], c["timestamp_ms"]) for c in collisions] == [
        ("failed", 20_000),
        ("failed", 30_000),
    ]
    assert [p["player"] for p in collisions[0]["players"]] == ["Al", "Bo"]
    assert [p["player"] for p in collisions[1]["players"]] == ["Al", "Cy"]
    # Al's later solo removal is never misread as a resolve, and doesn't strand anyone either.
    assert occs[0]["stranded"] == []


def test_helical_toxins_collisions_stranded_when_never_synced_with_anyone() -> None:
    debuffs = [_e_helical_apply(1, 10_000), _e_helical_remove(1, 40_000)]
    occ = entombed_sentinels_helical_toxins_collisions(
        debuffs, {}, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )[0]
    assert occ["collisions"] == []
    assert occ["stranded"] == [{"player": "Al", "class": "Priest"}]


def test_helical_toxins_collisions_same_pair_across_two_rounds_stays_separate() -> None:
    # Al and Bo resolve together in both intermissions -- confirmed against a real pull that
    # scoping only by target id (not by which round's own instance an event belongs to) let a
    # player's second-round removedebuff bleed into the first round's collision list too.
    debuffs = [
        _e_helical_apply(1, 10_000),
        _e_helical_apply(2, 10_050),
        _e_helical_remove(1, 15_000),
        _e_helical_remove(2, 15_000),
        _e_helical_apply(1, 100_000),
        _e_helical_apply(2, 100_050),
        _e_helical_remove(1, 105_000),
        _e_helical_remove(2, 105_000),
    ]
    occs = entombed_sentinels_helical_toxins_collisions(
        debuffs, {}, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    assert len(occs) == 2
    assert [c["timestamp_ms"] for c in occs[0]["collisions"]] == [15_000]
    assert [c["timestamp_ms"] for c in occs[1]["collisions"]] == [105_000]


def test_helical_toxins_collisions_lists_players_already_dead_before_the_round() -> (
    None
):
    # Cy died before this round started, so never got the debuff -- distinct from Al, who did
    # get it and is stranded (no synced event with anyone).
    debuffs = [_e_helical_apply(1, 10_000), _e_helical_remove(1, 40_000)]
    deaths_by_player = {"Cy": {"timestamp_ms": 9_000}}
    occ = entombed_sentinels_helical_toxins_collisions(
        debuffs, deaths_by_player, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )[0]
    assert occ["stranded"] == [{"player": "Al", "class": "Priest"}]
    assert occ["dead"] == [{"player": "Cy", "class": "Priest"}]


_PROTOVENOM_DEBUFF = 1296880
_PROTOVENOM_ERUPTION = 1296962


def _e_proto_apply(target_id: int, ts: int) -> dict:
    return {
        "timestamp": ts,
        "targetID": target_id,
        "abilityGameID": _PROTOVENOM_DEBUFF,
        "type": "applydebuff",
    }


def _e_proto_remove(target_id: int, ts: int) -> dict:
    return {
        "timestamp": ts,
        "targetID": target_id,
        "abilityGameID": _PROTOVENOM_DEBUFF,
        "type": "removedebuff",
    }


def _e_eruption(target_id: int, ts: int) -> dict:
    return {
        "timestamp": ts,
        "targetID": target_id,
        "abilityGameID": _PROTOVENOM_ERUPTION,
        "type": "damage",
    }


def test_protovenom_pairs_empty_for_non_matching_boss() -> None:
    assert (
        entombed_sentinels_shifting_protovenom_pairs(
            [], _NO_SIDES, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
        )
        == []
    )


def test_protovenom_pairs_reads_same_side_pair_clears() -> None:
    debuffs = [
        _e_proto_apply(1, 10_000),
        _e_proto_apply(2, 10_050),
        _e_proto_remove(1, 15_000),
        _e_proto_remove(2, 15_000),
    ]
    occs = entombed_sentinels_shifting_protovenom_pairs(
        debuffs, _NO_SIDES, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    assert len(occs) == 1
    assert occs[0]["unresolved"] == []
    assert occs[0]["pairs"] == [
        {
            "timestamp_ms": 15_000,
            "side": None,
            "players": [
                {"player": "Al", "class": "Priest"},
                {"player": "Bo", "class": "Priest"},
            ],
        }
    ]


def test_protovenom_pairs_unresolved_when_pull_ends_mid_intermission() -> None:
    debuffs = [_e_proto_apply(1, 10_000)]
    occ = entombed_sentinels_shifting_protovenom_pairs(
        debuffs, _NO_SIDES, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )[0]
    assert occ["pairs"] == []
    assert occ["unresolved"] == [{"player": "Al", "class": "Priest"}]


def test_protovenom_pairs_two_intermissions_stay_separate() -> None:
    debuffs = [
        _e_proto_apply(1, 10_000),
        _e_proto_apply(2, 10_050),
        _e_proto_remove(1, 15_000),
        _e_proto_remove(2, 15_000),
        _e_proto_apply(1, 100_000),
        _e_proto_apply(2, 100_050),
        _e_proto_remove(1, 105_000),
        _e_proto_remove(2, 105_000),
    ]
    occs = entombed_sentinels_shifting_protovenom_pairs(
        debuffs, _NO_SIDES, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    assert len(occs) == 2
    assert [p["timestamp_ms"] for p in occs[0]["pairs"]] == [15_000]
    assert [p["timestamp_ms"] for p in occs[1]["pairs"]] == [105_000]


def test_protovenom_pairs_splits_a_same_tick_four_way_merge_by_side() -> None:
    # Al+Bo (Left) and Cy+Di (Right) clear at the exact same millisecond -- two genuinely
    # separate pairs, confirmed against a real pull, that side alone can tell apart.
    debuffs = [
        _e_proto_apply(1, 10_000),
        _e_proto_apply(2, 10_010),
        _e_proto_apply(3, 10_020),
        _e_proto_apply(4, 10_030),
        _e_proto_remove(1, 20_000),
        _e_proto_remove(2, 20_000),
        _e_proto_remove(3, 20_000),
        _e_proto_remove(4, 20_000),
    ]
    sides = {"left_players": ["Al", "Bo"], "right_players": ["Cy", "Di"]}
    occ = entombed_sentinels_shifting_protovenom_pairs(
        debuffs, sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )[0]
    assert occ["unresolved"] == []
    assert len(occ["pairs"]) == 2
    by_side = {p["side"]: [x["player"] for x in p["players"]] for p in occ["pairs"]}
    assert by_side == {"Left": ["Al", "Bo"], "Right": ["Cy", "Di"]}


def test_protovenom_pairs_trusts_a_clean_two_person_cross_side_pair() -> None:
    # Confirmed against a real pull: the last two players left over across both sides can
    # legitimately clear together, so a clean cluster of exactly 2 shouldn't be split by side
    # the way a bigger merge is.
    debuffs = [
        _e_proto_apply(1, 10_000),
        _e_proto_apply(2, 10_010),
        _e_proto_remove(1, 20_000),
        _e_proto_remove(2, 20_000),
    ]
    sides = {"left_players": ["Al"], "right_players": ["Bo"]}
    occ = entombed_sentinels_shifting_protovenom_pairs(
        debuffs, sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )[0]
    assert occ["unresolved"] == []
    assert occ["pairs"] == [
        {
            "timestamp_ms": 20_000,
            "side": None,
            "players": [
                {"player": "Al", "class": "Priest"},
                {"player": "Bo", "class": "Priest"},
            ],
        }
    ]


def test_protovenom_pairs_flags_a_stray_mark_in_an_uneven_5_3_split() -> None:
    # Marking is usually a clean 4-per-side split, but confirmed against a real pull it's
    # sometimes uneven (5 on one side, 3 on the other) when a player gets marked with the
    # other side's circle by mistake. Left (Al/Bo/Cy) is short a partner, so Ha (really Right)
    # pairs with Cy to complete it -- attributed to Left, with Ha flagged as the stray.
    debuffs = [
        _e_proto_apply(1, 10_000),  # Al, Left
        _e_proto_apply(2, 10_010),  # Bo, Left
        _e_proto_apply(3, 10_020),  # Cy, Left
        _e_proto_apply(4, 10_030),  # Di, Right
        _e_proto_apply(5, 10_040),  # Ed, Right
        _e_proto_apply(6, 10_050),  # Fi, Right
        _e_proto_apply(7, 10_060),  # Gu, Right
        _e_proto_apply(8, 10_070),  # Ha, Right (the stray)
        _e_proto_remove(1, 20_000),
        _e_proto_remove(2, 20_000),
        _e_proto_remove(4, 21_000),
        _e_proto_remove(5, 21_000),
        _e_proto_remove(6, 22_000),
        _e_proto_remove(7, 22_000),
        _e_proto_remove(3, 23_000),
        _e_proto_remove(8, 23_000),
    ]
    sides = {
        "left_players": ["Al", "Bo", "Cy"],
        "right_players": ["Di", "Ed", "Fi", "Gu", "Ha"],
    }
    occ = entombed_sentinels_shifting_protovenom_pairs(
        debuffs, sides, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )[0]
    assert occ["unresolved"] == []
    cross_pair = next(p for p in occ["pairs"] if p["timestamp_ms"] == 23_000)
    assert cross_pair["side"] == "Left"
    assert cross_pair["players"] == [
        {"player": "Cy", "class": "Priest"},
        {"player": "Ha", "class": "Priest", "stray_side": "Right"},
    ]
    # The other three pairs are all clean, same-side, and unflagged.
    for p in occ["pairs"]:
        if p["timestamp_ms"] != 23_000:
            assert all("stray_side" not in pl for pl in p["players"])


def test_protovenom_eruptions_empty_when_no_hits() -> None:
    debuffs = [_e_proto_apply(1, 10_000)]
    assert (
        entombed_sentinels_protovenom_eruptions(
            debuffs, [], ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
        )
        == []
    )


def test_protovenom_eruptions_splits_marked_offenders_from_unmarked_victims() -> None:
    # Al is still marked (no remove yet) when the eruption lands on both Al and Bo; Bo was
    # never marked at all this pull.
    debuffs = [_e_proto_apply(1, 10_000), _e_proto_remove(1, 20_000)]
    damage = [_e_eruption(1, 15_000), _e_eruption(2, 15_002)]
    eruptions = entombed_sentinels_protovenom_eruptions(
        debuffs, damage, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    assert len(eruptions) == 1
    assert eruptions[0]["timestamp_ms"] == 15_000
    assert eruptions[0]["offenders"] == [{"player": "Al", "class": "Priest"}]
    assert eruptions[0]["victims"] == [{"player": "Bo", "class": "Priest"}]


def test_protovenom_eruptions_no_offender_after_the_player_already_cleared() -> None:
    # The eruption lands after Al's own instance already resolved -- Al reads as a bystander,
    # not an offender, since he wasn't carrying the debuff at that moment.
    debuffs = [_e_proto_apply(1, 10_000), _e_proto_remove(1, 12_000)]
    damage = [_e_eruption(1, 15_000)]
    eruptions = entombed_sentinels_protovenom_eruptions(
        debuffs, damage, ENTOMBED_ACTOR_LOOKUP, ENTOMBED_ROSTER
    )
    assert eruptions[0]["offenders"] == []
    assert eruptions[0]["victims"] == [{"player": "Al", "class": "Priest"}]


FONT_ACTORS = [
    {"id": 1, "name": "Alice", "subType": "DeathKnight"},
    {"id": 2, "name": "Bob", "subType": "Priest"},
    {"id": 3, "name": "Carol", "subType": "Mage"},
    {"id": 4, "name": "Dave", "subType": "Druid"},
    {"id": 5, "name": "Erin", "subType": "Rogue"},
    {"id": 6, "name": "Frank", "subType": "Paladin"},
]
FONT_SPOTS = {"Left": (-2000, 0), "Right": (2000, 0), "Middle": (0, 2000)}


def _font_roster() -> tuple[dict, list[dict]]:
    lookup = build_actor_lookup(FONT_ACTORS)
    roster = [
        {"id": actor_id, "name": info["name"], "class": info["class"]}
        for actor_id, info in lookup.items()
    ]
    return lookup, roster


def _feast_hits(waves: list[list[int]], start: int = 1000) -> list[dict]:
    """Ravenous Feast hits, one wave per inner list, 1.5s apart like the real mechanic."""
    return [
        {"targetID": tid, "abilityGameID": 1290662, "timestamp": start + i * 1500}
        for i, wave in enumerate(waves)
        for tid in wave
    ]


def _font_ticks(target_id: int, spot: str, count: int, start: int = 5000):
    """count Tainted Blood ticks 500ms apart (an apply, then refreshes), each paired with a
    position sample at that font spot."""
    x, y = FONT_SPOTS[spot]
    debuffs, positions = [], []
    for i in range(count):
        ts = start + i * 500
        debuffs.append(
            {
                "targetID": target_id,
                "abilityGameID": 1310102,
                "type": "applydebuff" if i == 0 else "refreshdebuff",
                "timestamp": ts,
            }
        )
        positions.append(
            {"targetID": target_id, "abilityGameID": 1, "timestamp": ts, "x": x, "y": y}
        )
    return debuffs, positions


def test_twin_fangs_font_soaks_columns_ticks_and_wrong_font() -> None:
    lookup, roster = _font_roster()
    # Left: Alice, Erin, Frank. Right: Bob. Middle: Carol. Dave isn't hit by the Feast but
    # soaks the Right font anyway. Frank soaks the Middle font despite being knocked Left, and
    # Erin never soaks. Alice's 3 ticks outweigh Frank's 2, so Left's spot stays on the left.
    damage_taken = _feast_hits([[1, 5, 6], [2], [3]])
    debuffs: list[dict] = []
    for tid, spot, count in [
        (1, "Left", 3),
        (6, "Middle", 2),
        (2, "Right", 4),
        (3, "Middle", 5),
        (4, "Right", 2),
    ]:
        d, pos = _font_ticks(tid, spot, count)
        debuffs += d
        damage_taken += pos
    sequences = group_soak_sequences(damage_taken, {}, lookup, roster)
    [feast] = twin_fangs_font_soaks(sequences, debuffs, damage_taken, lookup, roster)

    assert (feast["occurrence"], feast["timestamp_ms"], feast["total_ticks"]) == (
        1,
        1000,
        16,
    )
    columns = {
        c["side"]: [
            (p["player"], p["ticks"], p["soaked_side"], p["knocked"])
            for p in c["players"]
        ]
        for c in feast["sides"]
    }
    assert columns == {
        "Left": [
            ("Alice", 3, "Left", True),
            ("Frank", 2, "Middle", True),
            ("Erin", 0, None, True),
        ],
        "Right": [("Bob", 4, "Right", True), ("Dave", 2, "Right", False)],
        "Middle": [("Carol", 5, "Middle", True)],
    }


def test_twin_fangs_font_soaks_ignores_ticks_outside_the_window() -> None:
    lookup, roster = _font_roster()
    damage_taken = _feast_hits([[1], [2], [3]])
    d_in, pos_in = _font_ticks(1, "Left", 2)
    d_late, pos_late = _font_ticks(1, "Left", 2, start=1000 + 20_000 + 500)
    damage_taken += pos_in + pos_late
    sequences = group_soak_sequences(damage_taken, {}, lookup, roster)
    [feast] = twin_fangs_font_soaks(
        sequences, d_in + d_late, damage_taken, lookup, roster
    )
    assert feast["total_ticks"] == 2


def test_twin_fangs_font_soaks_skips_incomplete_feasts() -> None:
    lookup, roster = _font_roster()
    # A wipe mid-Feast leaves only two waves: no Middle group to place, so it's skipped.
    damage_taken = _feast_hits([[1], [2]])
    debuffs, positions = _font_ticks(1, "Left", 2)
    damage_taken += positions
    sequences = group_soak_sequences(damage_taken, {}, lookup, roster)
    assert twin_fangs_font_soaks(sequences, debuffs, damage_taken, lookup, roster) == []


def test_twin_fangs_font_soaks_empty_without_tainted_blood() -> None:
    lookup, roster = _font_roster()
    damage_taken = _feast_hits([[1], [2], [3]])
    sequences = group_soak_sequences(damage_taken, {}, lookup, roster)
    assert twin_fangs_font_soaks(sequences, [], damage_taken, lookup, roster) == []


# Broodling of Ithraz (Mythic Twin Fangs): actor 189, with real north-corner spawn spots.
BROODLING = 189
LEFT_MELEE_SPOT = (-2628, 68403)
RIGHT_MELEE_SPOT = (2541, 68315)
RIGHT_RANGED_SPOT = (3822, 65371)
FRONT_LEFT_SPOT = (-608, 69235)
FRONT_RIGHT_SPOT = (568, 69204)
# Standing between the bosses, a Counterspell reaches spots in several zones.
BETWEEN_BOSSES = (0, 66000)
BROODLING_LOOKUP = {
    1: {"name": "Alice", "class": "Paladin"},
    2: {"name": "Bob", "class": "Mage"},
}


def _rouse(ts: int) -> dict:
    return {"timestamp": ts, "type": "cast", "abilityGameID": 1308356, "sourceID": 172}


def _burst(ts: int, instance: int, kind: str = "begincast") -> dict:
    return {
        "timestamp": ts,
        "type": kind,
        "abilityGameID": 1308385,
        "sourceID": BROODLING,
        "sourceInstance": instance,
    }


def _broodling_kick(
    ts: int, instance: int, source: int = 1, ability: int = 96231
) -> dict:
    return {
        "timestamp": ts,
        "type": "interrupt",
        "sourceID": source,
        "targetID": BROODLING,
        "targetInstance": instance,
        "abilityGameID": ability,
        "ability_name": "Rebuke",
        "ability_icon": "spell_holy_rebuke.jpg",
        "extraAbilityGameID": 1308385,
    }


def _broodling_at(instance: int, spot: tuple[int, int]) -> dict:
    return {
        "timestamp": 0,
        "type": "damage",
        "targetID": BROODLING,
        "targetInstance": instance,
        "x": spot[0],
        "y": spot[1],
    }


def _kicker_cast(
    instance: int, spot: tuple[int, int], source: int = 1, ability: int = 96231
) -> dict:
    return {
        "timestamp": 2500,
        "type": "cast",
        "sourceID": source,
        "abilityGameID": ability,
        "targetID": BROODLING,
        "targetInstance": instance,
        "x": spot[0],
        "y": spot[1],
    }


def _broodling_waves(
    boss_casts: list[dict],
    interrupts: list[dict] | None = None,
    positions: list[dict] | None = None,
    damage: list[dict] | None = None,
    deaths: list[dict] | None = None,
    duration_ms: int = 600_000,
) -> list[dict]:
    return twin_fangs_broodling_waves(
        boss_casts,
        interrupts or [],
        positions or [],
        damage_taken=damage or [],
        deaths=deaths or [],
        actor_lookup=BROODLING_LOOKUP,
        fight_duration_ms=duration_ms,
    )


def test_twin_fangs_broodling_waves_pull_ending_mid_cast_is_not_a_miss() -> None:
    boss_casts = [
        _rouse(1000),
        _burst(2000, 1),  # kicked
        _burst(
            3000, 2
        ),  # never kicked, finished a Burst, then the pull ended mid-recast
        _burst(6000, 2, "cast"),
        _burst(6000, 2),
        _burst(7000, 3),  # still inside its first cast when the pull ended
    ]
    [wave] = _broodling_waves(
        boss_casts, interrupts=[_broodling_kick(2500, 1)], duration_ms=8000
    )
    kicked, missed, cut_off = wave["adds"]
    assert kicked["kick_status"] == "kicked"
    assert missed["kick_status"] == "missed"
    assert cut_off["kick_status"] == "pull_ended"
    assert (wave["kicked"], wave["missed"], wave["pull_ended"]) == (1, 1, 1)


def _player_death(ts: int, target: int) -> dict:
    return {
        "timestamp": ts,
        "targetID": target,
        "killingAbilityGameID": 1290336,
        "killing_ability_name": "Eternal Venom",
        "killing_ability_icon": "venom.jpg",
    }


def test_twin_fangs_broodling_waves_dead_before_and_died_during() -> None:
    boss_casts = [_rouse(10_000), _burst(11_000, 1), _burst(12_000, 2)]
    damage = [
        # Bob died at 2s, then took damage at 5s: battle rezzed, alive for the set.
        {"timestamp": 5000, "targetID": 2, "abilityGameID": 1},
    ]
    deaths = [
        _player_death(1000, 1),  # Alice, never back up
        _player_death(2000, 2),
        _player_death(13_000, 2),  # Bob again, while the adds are still casting
        _player_death(40_000, 1),  # long after the set: not in it
        _player_death(12_500, 999),  # not a roster player
    ]
    [wave] = _broodling_waves(
        boss_casts,
        interrupts=[_broodling_kick(11_500, 1), _broodling_kick(14_000, 2)],
        damage=damage,
        deaths=deaths,
    )
    assert wave["roster_size"] == 2
    assert wave["dead_before"] == [{"player": "Alice", "class": "Paladin"}]
    assert wave["died_during"] == [
        {
            "player": "Bob",
            "class": "Mage",
            "timestamp_ms": 13_000,
            "ability_id": 1290336,
            "ability_name": "Eternal Venom",
            "ability_icon": "venom.jpg",
        }
    ]


def test_twin_fangs_broodling_waves_died_during_runs_until_last_add_is_dealt_with() -> (
    None
):
    # Instance 1 is never kicked and keeps recasting, so the set stays live until its last
    # cast finishes at 20s.
    boss_casts = [
        _rouse(1000),
        _burst(2000, 1),
        _burst(5000, 1, "cast"),
        _burst(17_000, 1),
        _burst(20_000, 1, "cast"),
    ]
    deaths = [_player_death(19_000, 1), _player_death(24_000, 2)]
    [wave] = _broodling_waves(boss_casts, deaths=deaths)
    assert [d["player"] for d in wave["died_during"]] == ["Alice"]


def test_twin_fangs_broodling_waves_cast_that_would_have_finished_is_a_miss() -> None:
    boss_casts = [_rouse(1000), _burst(2000, 1)]
    # A full 3s cast fits before the pull ends at 5.5s, even if no completed cast was logged.
    [wave] = _broodling_waves(boss_casts, duration_ms=5500)
    assert wave["adds"][0]["kick_status"] == "missed"
    assert (wave["missed"], wave["pull_ended"]) == (1, 0)


def test_broodling_position_events_keeps_first_positioned_hit_per_add() -> None:
    def hit(ts: int, resource_actor: int | None, xy: tuple[int, int] | None) -> dict:
        event = {"timestamp": ts, "targetID": BROODLING, "targetInstance": 1}
        if resource_actor is not None:
            event["resourceActor"] = resource_actor
        if xy is not None:
            event["x"], event["y"] = xy
        return event

    damage = [
        hit(50, 1, (1, 1)),  # resources belong to the attacker, not the add
        hit(90, None, None),  # no position sampled
        hit(100, 2, (10, 20)),
        hit(200, 2, (99, 99)),
    ]
    assert broodling_position_events(damage, [], []) == [
        {
            "timestamp": 100,
            "type": "damage",
            "targetID": BROODLING,
            "targetInstance": 1,
            "x": 10,
            "y": 20,
        }
    ]


def test_broodling_position_events_matches_kicker_cast_by_source_and_instance() -> None:
    def cast(ts: int, source: int, instance: int) -> dict:
        return {
            "timestamp": ts,
            "type": "cast",
            "sourceID": source,
            "targetID": BROODLING,
            "targetInstance": instance,
            "abilityGameID": 78675,
            "resourceActor": 1,
            "x": ts,
            "y": 0,
        }

    casts = [
        cast(100, 1, 2),  # an earlier cast by the same kicker at the same add
        cast(400, 1, 2),  # the kick itself
        cast(450, 2, 2),  # someone else's cast at that add
        cast(460, 1, 3),  # the kicker's cast at a different add
        cast(900, 1, 2),  # after the interrupt
    ]
    interrupts = [
        # The interrupt's ability id (Solar Beam's 97547) differs from its cast's.
        _broodling_kick(500, 2, source=1, ability=97547),
        {**_broodling_kick(500, 3), "extraAbilityGameID": 1286399},
    ]
    assert broodling_position_events([], casts, interrupts) == [
        {
            "timestamp": 400,
            "type": "cast",
            "sourceID": 1,
            "abilityGameID": 78675,
            "targetID": BROODLING,
            "targetInstance": 2,
            "x": 400,
            "y": 0,
        }
    ]


def test_twin_fangs_broodling_waves_empty_without_rouse_the_brood() -> None:
    assert _broodling_waves([_burst(1000, 1)]) == []


def test_twin_fangs_broodling_waves_orders_by_first_begincast_and_numbers_per_zone() -> (
    None
):
    boss_casts = [
        _rouse(1000),
        # Instance 2 starts casting before instance 1: spawn order follows the casts.
        _burst(2000, 2),
        _burst(3000, 1),
        _burst(4000, 3),
        _burst(5000, 4),
        _rouse(60_000),
        _burst(61_000, 5),
    ]
    positions = [
        _broodling_at(1, LEFT_MELEE_SPOT),
        _broodling_at(2, FRONT_LEFT_SPOT),
        _broodling_at(3, FRONT_RIGHT_SPOT),
        # A yard off the spot still counts as it.
        _broodling_at(4, (LEFT_MELEE_SPOT[0] + 100, LEFT_MELEE_SPOT[1])),
        _broodling_at(5, LEFT_MELEE_SPOT),
    ]
    first, second = _broodling_waves(boss_casts, positions=positions)
    # The front spots count toward their side's melee.
    assert [(a["zone_label"], a["zone_number"]) for a in first["adds"]] == [
        ("Front left melee", 1),
        ("Left melee", 2),
        ("Front right melee", 1),
        ("Left melee", 3),
    ]
    assert first["adds"][0]["begincast_ms"] == 2000
    assert first["adds"][0]["position_source"] == "exact"
    # Numbering restarts every wave.
    assert second["timestamp_ms"] == 60_000
    assert [(a["zone_label"], a["zone_number"]) for a in second["adds"]] == [
        ("Left melee", 1)
    ]


def test_twin_fangs_broodling_waves_kicks_bursts_and_deaths() -> None:
    boss_casts = [
        _rouse(1000),
        _burst(2000, 1),
        _burst(3000, 2),
        _burst(5000, 2, "cast"),
        _burst(5000, 2),
        _burst(8000, 2, "cast"),
    ]
    damage = [
        {
            "timestamp": 5010,
            "abilityGameID": 1308386,
            "sourceID": BROODLING,
            "sourceInstance": 2,
            "targetID": 2,
        }
    ]
    deaths = [{"timestamp": 5100, "targetID": 2, "killingAbilityGameID": 1308386}]
    [wave] = _broodling_waves(
        boss_casts,
        interrupts=[_broodling_kick(2800, 1)],
        positions=[
            _broodling_at(1, RIGHT_MELEE_SPOT),
            _broodling_at(2, RIGHT_RANGED_SPOT),
        ],
        damage=damage,
        deaths=deaths,
    )
    kicked, missed = wave["adds"]
    assert (wave["kicked"], wave["missed"]) == (1, 1)
    assert kicked["kick"]["player"] == "Alice"
    assert kicked["kick"]["elapsed_ms"] == 800
    assert kicked["kick"]["remaining_ms"] == 2200
    assert kicked["kick"]["remaining_ms"] == 2200
    assert kicked["bursts"] == 0
    assert kicked["killed"] == []
    assert missed["kick"] is None
    assert missed["bursts"] == 2
    assert missed["killed"] == [{"player": "Bob", "class": "Mage"}]


def test_twin_fangs_broodling_waves_ignores_deaths_long_after_a_burst() -> None:
    boss_casts = [_rouse(1000), _burst(2000, 1), _burst(5000, 1, "cast")]
    damage = [
        {
            "timestamp": 5010,
            "abilityGameID": 1308386,
            "sourceID": BROODLING,
            "sourceInstance": 1,
            "targetID": 2,
        }
    ]
    deaths = [{"timestamp": 9000, "targetID": 2, "killingAbilityGameID": 1308386}]
    [wave] = _broodling_waves(boss_casts, damage=damage, deaths=deaths)
    assert wave["adds"][0]["killed"] == []


def test_twin_fangs_broodling_waves_burst_not_counted_once_kicked() -> None:
    boss_casts = [_rouse(1000), _burst(2000, 1), _burst(5000, 1, "cast")]
    [wave] = _broodling_waves(boss_casts, interrupts=[_broodling_kick(5000, 1)])
    assert wave["adds"][0]["bursts"] == 0


def test_twin_fangs_broodling_waves_phase_follows_the_bosses_corner() -> None:
    boss_casts = [
        _rouse(1000),
        _burst(2000, 1),
        _rouse(60_000),
        _burst(61_000, 2),
        _rouse(120_000),
        _burst(121_000, 3),
        _rouse(180_000),
        _burst(181_000, 4),
        _rouse(240_000),
        _burst(241_000, 5),
    ]
    south_east_spot = (7212, 59536)
    south_west_spot = (-4881, 55675)
    positions = [
        _broodling_at(1, LEFT_MELEE_SPOT),
        _broodling_at(2, LEFT_MELEE_SPOT),
        _broodling_at(3, south_east_spot),
        # Instance 4 has no position: its wave stays in the current phase.
        _broodling_at(5, south_west_spot),
    ]
    waves = _broodling_waves(boss_casts, positions=positions)
    assert [w["phase"] for w in waves] == [1, 1, 2, 2, 3]


def test_twin_fangs_broodling_waves_numbers_kick_range_add_when_group_is_known() -> (
    None
):
    boss_casts = [_rouse(1000), _burst(1500, 2), _burst(2000, 1), _burst(3000, 3)]
    # A melee kicker between the front left and left melee spots reaches both, and nothing
    # else: which spot is unknown, but it's left melee either way.
    between = (-1618, 68819)
    [wave] = _broodling_waves(
        boss_casts,
        interrupts=[_broodling_kick(2500, 1)],
        positions=[
            _broodling_at(2, LEFT_MELEE_SPOT),
            _kicker_cast(1, between),
            _broodling_at(3, LEFT_MELEE_SPOT),
        ],
    )
    first, ambiguous, third = wave["adds"]
    assert ambiguous["candidate_zones"] == ["front_left", "left_melee"]
    assert ambiguous["zone"] is None
    assert ambiguous["group"] == "left_melee"
    assert ambiguous["zone_label"] == "Front left melee or Left melee"
    assert ambiguous["zone_number"] == 2
    assert (third["zone_number"], third["number_uncertain"]) == (3, False)


def test_twin_fangs_broodling_waves_falls_back_to_kick_range() -> None:
    boss_casts = [_rouse(1000), _burst(2000, 1)]
    # A melee kicker standing on the right melee spots can only reach right melee.
    [wave] = _broodling_waves(
        boss_casts,
        interrupts=[_broodling_kick(2500, 1)],
        positions=[_kicker_cast(1, RIGHT_MELEE_SPOT)],
    )
    [add] = wave["adds"]
    assert add["zone"] == "right_melee"
    assert add["zone_label"] == "Right melee"
    assert add["position_source"] == "kick_range"


def test_twin_fangs_broodling_waves_long_range_kick_stays_ambiguous() -> None:
    boss_casts = [_rouse(1000), _burst(2000, 1)]
    [wave] = _broodling_waves(
        boss_casts,
        interrupts=[_broodling_kick(2500, 1, source=2, ability=2139)],
        positions=[_kicker_cast(1, BETWEEN_BOSSES, source=2, ability=2139)],
    )
    [add] = wave["adds"]
    assert add["zone"] is None
    assert add["zone_number"] is None
    assert len(add["candidate_zones"]) > 1
    assert add["zone_label"].count(" or ") == len(add["candidate_zones"]) - 1


def test_twin_fangs_broodling_waves_unlisted_kick_leaves_spot_unknown() -> None:
    boss_casts = [_rouse(1000), _burst(2000, 1)]
    [wave] = _broodling_waves(
        boss_casts,
        interrupts=[_broodling_kick(2500, 1, ability=12345)],
        positions=[_kicker_cast(1, RIGHT_MELEE_SPOT, ability=12345)],
    )
    [add] = wave["adds"]
    assert add["zone_label"] == "Unknown"
    assert add["position_source"] is None
    assert add["kick"]["player"] == "Alice"


def test_twin_fangs_broodling_waves_unknown_spot_flags_every_later_number() -> None:
    boss_casts = [_rouse(1000), _burst(2000, 1), _burst(3000, 2), _burst(4000, 3)]
    # Instance 1 was never hit or kicked, so it has no position at all.
    positions = [_broodling_at(2, LEFT_MELEE_SPOT), _broodling_at(3, RIGHT_RANGED_SPOT)]
    [wave] = _broodling_waves(boss_casts, positions=positions)
    unknown, left, right = wave["adds"]
    assert unknown["zone_label"] == "Unknown"
    assert unknown["zone_number"] is None
    assert (left["zone_number"], left["number_uncertain"]) == (1, True)
    assert (right["zone_number"], right["number_uncertain"]) == (1, True)


def test_twin_fangs_broodling_waves_ambiguous_spot_only_flags_its_candidate_zones() -> (
    None
):
    boss_casts = [
        _rouse(1000),
        _burst(1500, 4),
        _burst(2000, 1),
        _burst(3000, 2),
        _burst(4000, 3),
    ]
    # Counterspell from out past the left ranged spots reaches only left spots.
    far_left = (-5500, 64000)
    positions = [
        _kicker_cast(1, far_left, source=2, ability=2139),
        _broodling_at(4, LEFT_MELEE_SPOT),
        _broodling_at(2, LEFT_MELEE_SPOT),
        _broodling_at(3, RIGHT_MELEE_SPOT),
    ]
    [wave] = _broodling_waves(
        boss_casts,
        interrupts=[_broodling_kick(2500, 1, source=2, ability=2139)],
        positions=positions,
    )
    earlier, ambiguous, left, right = wave["adds"]
    assert ambiguous["candidate_zones"] == ["left_melee", "left_ranged"]
    # Only adds after the ambiguous one can have been shifted.
    assert earlier["number_uncertain"] is False
    assert (left["zone_number"], left["number_uncertain"]) == (2, True)
    assert right["zone"] not in ambiguous["candidate_zones"]
    assert right["number_uncertain"] is False


def _as_mythic_egg(events: list[dict]) -> list[dict]:
    """The same events under Mythic's egg debuff name (see ULATEK_EGG_DEBUFF_NAMES)."""
    return [
        {**e, "ability_name": "Noxious Shell"}
        if e.get("ability_name") == "Malignant Shell"
        else e
        for e in events
    ]


def test_ulatek_egg_violations_recognises_mythic_debuff() -> None:
    actor_lookup = build_actor_lookup(ACTORS)
    closed = _as_mythic_egg(_egg_debuff(1, applied=1000, removed=10000))
    assert (
        len(ulatek_egg_violations([_egg_hit(1, 5000)], closed, [], actor_lookup)) == 1
    )

    # An open interval is corroborated by Noxious Shell's own self-damage tick.
    open_interval = _as_mythic_egg(_egg_debuff(1, applied=1000, removed=None))
    ticks = _as_mythic_egg([_egg_tick(1, 4500)])
    violations = ulatek_egg_violations(
        ticks, open_interval, [_egg_death(1, 5000)], actor_lookup
    )
    assert [v["died"] for v in violations] == [True]


def test_ulatek_egg_pickups_recognises_mythic_debuff() -> None:
    debuffs = _as_mythic_egg(
        [_egg_apply(1, 10_000), _egg_remove(1, 20_000)]
        + [_egg_apply(tid, 200_000 + tid) for tid in range(1, 7)]
        + [_egg_remove(tid, 200_020 + tid) for tid in range(1, 7)]
    )
    intermissions = ulatek_egg_pickups(
        debuffs,
        _split_egg_positions(200_000),
        {},
        EGG_PICKUP_ACTOR_LOOKUP,
        EGG_PICKUP_ROSTER,
    )
    assert len(intermissions) == 1
    assert intermissions[0]["helped"] == 6
    outside = ulatek_egg_outside_pickups(
        debuffs, intermissions, EGG_PICKUP_ACTOR_LOOKUP, EGG_PICKUP_ROSTER
    )
    assert {o["player"]: o["pickups"] for o in outside}["Ann"] == 1
