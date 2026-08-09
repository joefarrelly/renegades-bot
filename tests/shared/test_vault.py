from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from shared.vault import (
    current_week_start,
    meets_mplus_requirement,
    vault_option_count,
    world_activity_count,
)

UTC = ZoneInfo("UTC")


def _runs(*levels: int) -> list[dict]:
    return [{"keystone_level": lvl} for lvl in levels]


def test_meets_mplus_requirement_needs_at_least_8_runs() -> None:
    assert not meets_mplus_requirement(_runs(20, 20, 20, 20, 20, 20, 20))


def test_meets_mplus_requirement_gated_on_8th_highest() -> None:
    # 8 runs, but the 8th-highest (lowest here) is below the requirement level.
    assert not meets_mplus_requirement(_runs(20, 20, 20, 20, 20, 20, 20, 9))
    assert meets_mplus_requirement(_runs(20, 20, 20, 20, 20, 20, 20, 10))


def test_meets_mplus_requirement_ignores_run_order() -> None:
    assert meets_mplus_requirement(_runs(10, 15, 10, 10, 12, 10, 10, 10))


def test_world_activity_count_delves_sum_and_prey_count_separately() -> None:
    count = world_activity_count(
        world_clears=[{"count": 2}, {"count": 1}],
        prey_clears=[{"id": 1}, {"id": 2}],
        weekly_quest_clears=None,
        haranir_clears=None,
        abundance_clears=None,
        fortify_clears=None,
        special_assignment_clears=None,
        stormarion_clears=None,
    )
    assert count == 5  # 3 delves + 2 prey hunts


def test_world_activity_count_single_credit_sources_cap_at_one() -> None:
    count = world_activity_count(
        world_clears=None,
        prey_clears=None,
        weekly_quest_clears=[{"id": 1}, {"id": 2}, {"id": 3}],
        haranir_clears=[{"id": 1}],
        abundance_clears=[{"id": 1}],
        fortify_clears=[{"id": 1}],
        special_assignment_clears=None,
        stormarion_clears=None,
    )
    assert count == 4  # each source contributes at most 1 regardless of entry count


def test_vault_option_count_sums_across_raid_mplus_world() -> None:
    vault = SimpleNamespace(
        raid_kills=[1, 2, 3, 4],  # clears the 2 and 4 thresholds, not 6
        mplus_runs=_runs(10, 10, 10, 10, 10),  # clears 1 and 4 thresholds, not 8
        world_clears=[{"count": 2}],  # clears the 2 threshold, not 4/8
        prey_clears=None,
        weekly_quest_clears=None,
        haranir_clears=None,
        abundance_clears=None,
        fortify_clears=None,
        special_assignment_clears=None,
        stormarion_clears=None,
    )
    assert vault_option_count(vault) == 2 + 2 + 1


def test_vault_option_count_treats_none_lists_as_empty() -> None:
    vault = SimpleNamespace(
        raid_kills=None,
        mplus_runs=None,
        world_clears=None,
        prey_clears=None,
        weekly_quest_clears=None,
        haranir_clears=None,
        abundance_clears=None,
        fortify_clears=None,
        special_assignment_clears=None,
        stormarion_clears=None,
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
