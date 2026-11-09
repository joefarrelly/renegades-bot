from datetime import date, timedelta
from types import SimpleNamespace

from web.routers.checks import (
    _crest_cell,
    _crest_cells,
    _season_week_numbers,
    _socket_cell,
    _upgrade_cell,
    _venomforged_cell,
)

WEEK_1 = date(2026, 8, 19)


def _weeks(count: int) -> list[date]:
    return [WEEK_1 + timedelta(weeks=i) for i in range(count)]


def test_crest_cell_capped_shows_only_the_total() -> None:
    assert _crest_cell(550, 5, 50) == {"text": "550", "known": True, "capped": True}


def test_crest_cell_over_target_is_capped_and_shows_only_the_total() -> None:
    assert _crest_cell(600, 5, 50) == {"text": "600", "known": True, "capped": True}


def test_crest_cell_not_capped_one_short() -> None:
    assert _crest_cell(549, 5, 50) == {
        "text": "549/550",
        "known": True,
        "capped": False,
    }


def test_crest_cell_zero_earned_is_known_not_capped() -> None:
    cell = _crest_cell(0, 1, 50)
    assert cell["known"] is True
    assert cell["capped"] is False


def test_crest_cell_unknown_without_synced_total() -> None:
    assert _crest_cell(None, 5, 50) == {"text": "-", "known": False, "capped": False}


def test_crest_cell_unknown_without_season_week() -> None:
    assert _crest_cell(550, None, 50) == {"text": "-", "known": False, "capped": False}


def test_crest_cells_uses_each_tiers_own_bonus() -> None:
    vault = SimpleNamespace(myth_crests_earned=550, hero_crests_earned=580)
    cells = _crest_cells(vault, 5)
    assert cells["myth"]["text"] == "550"
    assert cells["hero"]["text"] == "580"


def test_crest_cells_uncapped_tier_shows_progress_against_its_own_target() -> None:
    vault = SimpleNamespace(myth_crests_earned=540, hero_crests_earned=570)
    cells = _crest_cells(vault, 5)
    assert cells["myth"]["text"] == "540/550"
    assert cells["hero"]["text"] == "570/580"


def test_crest_cells_all_unknown_without_a_vault_row() -> None:
    cells = _crest_cells(None, 5)
    assert cells["myth"]["known"] is False
    assert cells["hero"]["known"] is False


def test_season_week_numbers_count_from_first_synced_week() -> None:
    weeks = _weeks(5)
    assert _season_week_numbers(weeks, WEEK_1, None) == {
        weeks[0]: 1,
        weeks[1]: 2,
        weeks[2]: 3,
        weeks[3]: 4,
        weeks[4]: 5,
    }


def test_season_week_numbers_shift_down_by_preseason_weeks() -> None:
    season = SimpleNamespace(
        preseason_start_date=WEEK_1, season_start_date=WEEK_1 + timedelta(weeks=2)
    )
    weeks = _weeks(3)
    assert _season_week_numbers(weeks, WEEK_1, season) == {
        weeks[0]: -1,
        weeks[1]: 0,
        weeks[2]: 1,
    }


def test_season_week_numbers_ignore_season_missing_a_date() -> None:
    season = SimpleNamespace(preseason_start_date=WEEK_1, season_start_date=None)
    assert _season_week_numbers(_weeks(1), WEEK_1, season) == {WEEK_1: 1}


def test_season_week_numbers_empty_without_any_synced_week() -> None:
    assert _season_week_numbers(_weeks(3), None, None) == {}


def _gear(
    slot: str, venomforged: bool, item_level: int | None = 337
) -> SimpleNamespace:
    return SimpleNamespace(slot=slot, venomforged=venomforged, item_level=item_level)


def test_venomforged_cell_counts_done_out_of_five() -> None:
    rows = [
        _gear("neck", False),
        _gear("trinket1", False),
        _gear("trinket2", False),
        _gear("main_hand", True),
        _gear("off_hand", True),
    ]
    assert _venomforged_cell(rows) == {"done": 2, "total": 5}


def test_venomforged_cell_out_of_four_without_off_hand() -> None:
    rows = [
        _gear("neck", True),
        _gear("trinket1", True),
        _gear("trinket2", True),
        _gear("main_hand", True),
    ]
    assert _venomforged_cell(rows) == {"done": 4, "total": 4}


def test_venomforged_cell_ignores_slots_that_cannot_be_upgraded() -> None:
    rows = [_gear("main_hand", True), _gear("head", True), _gear("finger1", True)]
    assert _venomforged_cell(rows) == {"done": 1, "total": 1}


def test_venomforged_cell_drops_slots_already_at_exempt_item_level() -> None:
    rows = [
        _gear("neck", True),
        _gear("trinket1", False, item_level=344),
        _gear("trinket2", False, item_level=343),
        _gear("main_hand", True, item_level=None),
    ]
    assert _venomforged_cell(rows) == {"done": 2, "total": 3}


def test_venomforged_cell_none_without_synced_gear() -> None:
    assert _venomforged_cell([]) is None
    assert _venomforged_cell([_gear("head", False)]) is None


def _sockets(slot: str, socket_count: int | None) -> SimpleNamespace:
    return SimpleNamespace(slot=slot, socket_count=socket_count)


FULLY_SOCKETED = [
    _sockets("head", 1),
    _sockets("neck", 2),
    _sockets("wrist", 1),
    _sockets("waist", 1),
    _sockets("finger1", 1),
    _sockets("finger2", 1),
]


def test_socket_cell_fully_socketed_is_seven_of_seven() -> None:
    assert _socket_cell(FULLY_SOCKETED) == {"done": 7, "total": 7, "missing": ""}


def test_socket_cell_lists_short_slots_including_partial_neck() -> None:
    rows = [
        _sockets("head", 0),
        _sockets("neck", 1),
        _sockets("wrist", 1),
        _sockets("finger1", 1),
        _sockets("finger2", 1),
    ]
    assert _socket_cell(rows) == {
        "done": 4,
        "total": 7,
        "missing": "Head, Neck, Waist",
    }


def test_socket_cell_extra_sockets_do_not_cover_missing_ones() -> None:
    rows = [
        _sockets("head", 0),
        _sockets("neck", 3),
        _sockets("chest", 2),
        *FULLY_SOCKETED[2:],
    ]
    assert _socket_cell(rows)["done"] == 6


def test_socket_cell_none_until_socket_counts_synced() -> None:
    assert _socket_cell([]) is None
    assert _socket_cell([_sockets("head", None), _sockets("neck", None)]) is None
    assert _socket_cell([_sockets("chest", 3)]) is None


def test_crest_cell_uncapped_week_is_capped_whatever_the_total() -> None:
    assert _crest_cell(120, 9, 50, uncapped=True) == {
        "text": "120",
        "known": True,
        "capped": True,
    }


def test_crest_cell_uncapped_week_without_a_synced_total_stays_unknown() -> None:
    assert _crest_cell(None, 9, 50, uncapped=True)["known"] is False


def test_crest_cells_uncapped_applies_to_both_tiers() -> None:
    vault = SimpleNamespace(myth_crests_earned=10, hero_crests_earned=10)
    cells = _crest_cells(vault, 9, uncapped=True)
    assert cells["myth"]["capped"] is True
    assert cells["hero"]["capped"] is True


def test_upgrade_cell_names_non_myth_slots_in_paperdoll_order() -> None:
    cell = _upgrade_cell(
        [
            ("finger2", [6652, 13668, 12846]),
            ("head", [13334, 12854]),
            ("hands", [6652, 12835]),
        ]
    )
    assert cell == {
        "upgrades_left": 3,
        "non_myth": 2,
        "non_myth_title": "Hands (Champion)\nRing 2 (Hero)",
    }


def test_upgrade_cell_all_myth_has_empty_title() -> None:
    assert _upgrade_cell([("head", [13334, 12854])])["non_myth_title"] == ""
