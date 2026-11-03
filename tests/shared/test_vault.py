from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from shared.vault import (
    CREST_WEEKLY_CAP_STEP,
    HERO_CREST_UNCAPPED_BONUS,
    MYTH_CREST_UNCAPPED_BONUS,
    crest_target,
    crests_uncapped,
    current_week_start,
    meets_mplus_requirement,
    mplus_runs_required,
    qualifying_mplus_run_count,
    ranked_mplus_row,
    vault_option_count,
    world_activity_count,
)

UTC = ZoneInfo("UTC")


def _runs(*levels: int) -> list[dict]:
    return [{"dungeon_name": "Test Dungeon", "keystone_level": lvl} for lvl in levels]


def _dungeon_clears(
    *difficulties: str, dungeon_name: str = "Other Dungeon"
) -> list[dict]:
    return [{"dungeon_name": dungeon_name, "difficulty": d} for d in difficulties]


def test_meets_mplus_requirement_needs_at_least_8_runs() -> None:
    assert not meets_mplus_requirement(_runs(20, 20, 20, 20, 20, 20, 20), [], 3)


def test_meets_mplus_requirement_gated_on_8th_highest() -> None:
    # 8 runs, but the 8th-highest (lowest here) is below the requirement level.
    assert not meets_mplus_requirement(_runs(20, 20, 20, 20, 20, 20, 20, 9), [], 3)
    assert meets_mplus_requirement(_runs(20, 20, 20, 20, 20, 20, 20, 10), [], 3)


def test_meets_mplus_requirement_ignores_run_order() -> None:
    assert meets_mplus_requirement(_runs(10, 15, 10, 10, 12, 10, 10, 10), [], 3)


def test_meets_mplus_requirement_respects_lower_slots_required() -> None:
    # Only 4 runs, all at the requirement level: clears the 2-slots-required bar (4th-highest
    # threshold) but not the default 3-slots-required bar (8th-highest threshold).
    runs = _runs(10, 10, 10, 10)
    assert meets_mplus_requirement(runs, [], 2)
    assert not meets_mplus_requirement(runs, [], 3)


def test_meets_mplus_requirement_off_always_met() -> None:
    assert meets_mplus_requirement([], [], 0)


def test_meets_mplus_requirement_dungeon_clears_fill_slots_but_never_qualify() -> None:
    # 7 real +10s plus one Heroic dungeon clear: fills all 8 slots count-wise, but the 8th-ranked
    # entry is the Heroic clear, not a keystone run at/above the requirement level.
    runs = _runs(10, 10, 10, 10, 10, 10, 10)
    assert not meets_mplus_requirement(runs, _dungeon_clears("HEROIC"), 3)


def test_ranked_mplus_row_keystones_always_outrank_dungeon_clears() -> None:
    # Even a +2 keystone outranks a Mythic-0 clear, regardless of list order.
    ranked = ranked_mplus_row(_runs(2), _dungeon_clears("MYTHIC"))
    assert [entry["kind"] for entry in ranked] == ["keystone", "dungeon"]


def test_ranked_mplus_row_excludes_dungeon_clear_for_a_keystoned_dungeon() -> None:
    # Blizzard's dungeon-encounters endpoint logs a residual MYTHIC-difficulty completion for a
    # dungeon entered via keystone this week, alongside the real keystone run itself -- must not
    # count as a second, separate M+ row entry for the same dungeon.
    ranked = ranked_mplus_row(
        _runs(8), _dungeon_clears("MYTHIC", dungeon_name="Test Dungeon")
    )
    assert len(ranked) == 1
    assert ranked[0]["kind"] == "keystone"


def test_ranked_mplus_row_keeps_dungeon_clear_for_a_different_dungeon() -> None:
    ranked = ranked_mplus_row(
        _runs(8), _dungeon_clears("MYTHIC", dungeon_name="Other Dungeon")
    )
    assert len(ranked) == 2


def test_ranked_mplus_row_orders_dungeon_clears_by_difficulty() -> None:
    ranked = ranked_mplus_row([], _dungeon_clears("NORMAL", "MYTHIC", "HEROIC"))
    assert [entry["difficulty"] for entry in ranked] == ["MYTHIC", "HEROIC", "NORMAL"]


def test_qualifying_mplus_run_count_only_counts_runs_at_or_above_requirement_level() -> (
    None
):
    assert qualifying_mplus_run_count(_runs(10, 9, 15, 8)) == 2


def test_mplus_runs_required_maps_slots_to_run_count() -> None:
    assert mplus_runs_required(1) == 1
    assert mplus_runs_required(2) == 4
    assert mplus_runs_required(3) == 8
    assert mplus_runs_required(0) == 0


def _world_vault(**clears: list[dict] | None) -> SimpleNamespace:
    fields = (
        "world_clears",
        "prey_clears",
        "weekly_quest_clears",
        "haranir_clears",
        "abundance_clears",
        "fortify_clears",
        "special_assignment_clears",
        "stormarion_clears",
        "purging_the_vaults_clears",
    )
    return SimpleNamespace(**{field: clears.get(field) for field in fields})


def test_world_activity_count_delves_sum_and_prey_count_separately() -> None:
    vault = _world_vault(
        world_clears=[{"count": 2}, {"count": 1}],
        prey_clears=[{"id": 1}, {"id": 2}],
    )
    assert world_activity_count(vault) == 5  # 3 delves + 2 prey hunts


def test_world_activity_count_single_credit_sources_cap_at_one() -> None:
    vault = _world_vault(
        weekly_quest_clears=[{"id": 1}, {"id": 2}, {"id": 3}],
        haranir_clears=[{"id": 1}],
        abundance_clears=[{"id": 1}],
        fortify_clears=[{"id": 1}],
    )
    assert (
        world_activity_count(vault) == 4
    )  # each contributes at most 1 regardless of entries


def test_world_activity_count_purging_the_vaults_separate_from_meta_quest() -> None:
    # Fazzbloom, 2026-10-19: 4 Labyrinth delves + 1 Kindo'jan kill + Purging + 1 Prey = 7/8.
    vault = _world_vault(
        world_clears=[
            {"delve": "Kindo'jan's Labyrinth delves", "count": 4},
            {"delve": "Kindo'jan kills", "count": 1},
        ],
        prey_clears=[{"quest_id": 95022}],
        weekly_quest_clears=[{"quest_id": 93766}],
        purging_the_vaults_clears=[{"quest_id": 95520}],
    )
    assert world_activity_count(vault) == 8  # the Meta Quest adds its own 1 on top of 7


def test_world_activity_count_no_row_is_zero() -> None:
    assert world_activity_count(None) == 0
    assert world_activity_count(_world_vault()) == 0


def test_vault_option_count_sums_across_raid_mplus_world() -> None:
    vault = SimpleNamespace(
        raid_kills=[1, 2, 3, 4],  # clears the 2 and 4 thresholds, not 6
        mplus_runs=_runs(10, 10, 10, 10, 10),  # clears 1 and 4 thresholds, not 8
        dungeon_clears=None,
        world_clears=[{"count": 2}],  # clears the 2 threshold, not 4/8
        prey_clears=None,
        weekly_quest_clears=None,
        haranir_clears=None,
        abundance_clears=None,
        fortify_clears=None,
        special_assignment_clears=None,
        stormarion_clears=None,
        purging_the_vaults_clears=None,
    )
    assert vault_option_count(vault) == 2 + 2 + 1


def test_vault_option_count_dungeon_clears_count_toward_mplus_slots() -> None:
    vault = SimpleNamespace(
        raid_kills=None,
        mplus_runs=_runs(10),  # 1 real run
        dungeon_clears=_dungeon_clears(
            "HEROIC", "HEROIC", "NORMAL"
        ),  # + 3 non-keystone clears
        world_clears=None,
        prey_clears=None,
        weekly_quest_clears=None,
        haranir_clears=None,
        abundance_clears=None,
        fortify_clears=None,
        special_assignment_clears=None,
        stormarion_clears=None,
        purging_the_vaults_clears=None,
    )
    # 4 total M+ row entries: clears the 1 and 4 thresholds, not 8.
    assert vault_option_count(vault) == 2


def test_vault_option_count_ignores_keystones_residual_mythic_clear() -> None:
    vault = SimpleNamespace(
        raid_kills=None,
        mplus_runs=_runs(10, 10, 10),
        # The same keystoned dungeon's residual MYTHIC encounter record, not a 4th run.
        dungeon_clears=_dungeon_clears("MYTHIC", dungeon_name="Test Dungeon"),
        world_clears=None,
        prey_clears=None,
        weekly_quest_clears=None,
        haranir_clears=None,
        abundance_clears=None,
        fortify_clears=None,
        special_assignment_clears=None,
        stormarion_clears=None,
        purging_the_vaults_clears=None,
    )
    assert vault_option_count(vault) == 1


def test_vault_option_count_treats_none_lists_as_empty() -> None:
    vault = SimpleNamespace(
        raid_kills=None,
        mplus_runs=None,
        dungeon_clears=None,
        world_clears=None,
        prey_clears=None,
        weekly_quest_clears=None,
        haranir_clears=None,
        abundance_clears=None,
        fortify_clears=None,
        special_assignment_clears=None,
        stormarion_clears=None,
        purging_the_vaults_clears=None,
    )
    assert vault_option_count(vault) == 0


def test_current_week_start_before_bst_reset_is_previous_wednesday() -> None:
    just_before_reset = datetime(2026, 8, 12, 4, 59, tzinfo=UTC)
    assert current_week_start(just_before_reset) == date(2026, 8, 5)


def test_current_week_start_at_bst_reset_is_that_wednesday() -> None:
    at_reset = datetime(2026, 8, 12, 5, 0, tzinfo=UTC)
    assert current_week_start(at_reset) == date(2026, 8, 12)


def test_current_week_start_at_gmt_reset_is_one_hour_later_in_utc() -> None:
    just_before_reset = datetime(2026, 1, 7, 5, 59, tzinfo=UTC)
    assert current_week_start(just_before_reset) == date(2025, 12, 31)

    at_reset = datetime(2026, 1, 7, 6, 0, tzinfo=UTC)
    assert current_week_start(at_reset) == date(2026, 1, 7)


def test_current_week_start_mid_week_snaps_back_to_last_wednesday() -> None:
    saturday = datetime(2026, 8, 15, 12, 0, tzinfo=UTC)
    assert current_week_start(saturday) == date(2026, 8, 12)


def test_crest_target_is_cumulative_cap_plus_uncapped_bonus() -> None:
    assert crest_target(5, MYTH_CREST_UNCAPPED_BONUS) == 550
    assert crest_target(5, HERO_CREST_UNCAPPED_BONUS) == 580


def test_crest_target_grows_by_step_each_week() -> None:
    assert crest_target(6, MYTH_CREST_UNCAPPED_BONUS) - crest_target(
        5, MYTH_CREST_UNCAPPED_BONUS
    ) == (CREST_WEEKLY_CAP_STEP)


def test_crest_target_preseason_week_is_only_the_bonus() -> None:
    assert crest_target(0, MYTH_CREST_UNCAPPED_BONUS) == MYTH_CREST_UNCAPPED_BONUS
    assert crest_target(-2, MYTH_CREST_UNCAPPED_BONUS) == MYTH_CREST_UNCAPPED_BONUS


UNCAP_WEEK = date(2026, 10, 21)


def _season(crests_uncapped_date: date | None) -> SimpleNamespace:
    return SimpleNamespace(crests_uncapped_date=crests_uncapped_date)


def test_crests_uncapped_from_the_week_containing_the_date() -> None:
    noticed_thursday = _season(date(2026, 10, 22))
    assert crests_uncapped(UNCAP_WEEK, noticed_thursday) is True
    assert crests_uncapped(date(2026, 10, 28), noticed_thursday) is True


def test_crests_still_capped_the_week_before() -> None:
    assert crests_uncapped(date(2026, 10, 14), _season(UNCAP_WEEK)) is False
    assert crests_uncapped(date(2026, 10, 14), _season(date(2026, 10, 27))) is False


def test_crests_capped_without_a_date_or_season() -> None:
    assert crests_uncapped(UNCAP_WEEK, _season(None)) is False
    assert crests_uncapped(UNCAP_WEEK, None) is False
