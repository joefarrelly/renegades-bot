from datetime import datetime
from types import SimpleNamespace

from shared.vault import LONDON
from web.routers.public_vault import (
    build_board,
    raider_checks,
    reset_countdown,
    week_elapsed_percent,
)

DONE_VENOMFORGED = {"done": 5, "total": 5}
DONE_SOCKETS = {"done": 7, "total": 7, "missing": ""}
DONE_UPGRADES = {"upgrades_left": 0, "non_myth": 0, "non_myth_title": ""}
CAPPED = {"text": "550", "known": True, "capped": True}


def _row(name: str = "Ann", **overrides) -> dict:
    raider = SimpleNamespace(
        character_name=name,
        wow_class="Priest",
        vault_mplus_done=overrides.pop("vault_mplus_done", False),
        vault_crests_done=overrides.pop("vault_crests_done", False),
    )
    row = {
        "raider": raider,
        "current_vault": None,
        "meets_requirement": True,
        "venomforged": DONE_VENOMFORGED,
        "sockets": DONE_SOCKETS,
        "upgrades": DONE_UPGRADES,
        "weeks": [{"crests": {"myth": CAPPED}}],
    }
    myth = overrides.pop("myth", None)
    if myth is not None:
        row["weeks"] = [{"crests": {"myth": myth}}]
    row.update(overrides)
    return row


def _statuses(row: dict) -> dict[str, str]:
    return {key: check["status"] for key, check in raider_checks(row, 3).items()}


def test_fully_done_raider_is_done_on_every_check() -> None:
    assert set(_statuses(_row()).values()) == {"done"}


def test_mplus_below_bar_shows_qualifying_runs_against_required() -> None:
    vault = SimpleNamespace(mplus_runs=[{"keystone_level": 12}, {"keystone_level": 8}])
    check = raider_checks(_row(meets_requirement=False, current_vault=vault), 3)[
        "mplus"
    ]
    assert check["status"] == "missing"
    assert check["detail"] == "1/8 at +10"
    assert check["shortfall"] == 7


def test_mplus_without_a_vault_row_is_missing_not_unknown() -> None:
    check = raider_checks(_row(meets_requirement=False), 3)["mplus"]
    assert check["status"] == "missing"
    assert check["detail"] == "0/8 at +10"


def test_mplus_done_override_switches_to_options_bar() -> None:
    row = _row(meets_requirement=False, vault_mplus_done=True)
    check = raider_checks(row, 3)["mplus"]
    assert check["detail"] == "0/3 options"


def test_crests_done_override_beats_uncapped_total() -> None:
    uncapped = {"text": "500/550", "known": True, "capped": False}
    assert _statuses(_row(myth=uncapped, vault_crests_done=True))["crests"] == "done"
    assert raider_checks(_row(myth=uncapped), 3)["crests"]["detail"] == "500/550"


def test_unsynced_data_is_unknown_and_never_outstanding() -> None:
    unknown_myth = {"text": "-", "known": False, "capped": False}
    row = _row(venomforged=None, sockets=None, upgrades=None, myth=unknown_myth)
    build_board([row], 3)
    assert row["outstanding"] == []
    assert _statuses(row)["sockets"] == "unknown"


def test_socket_tip_names_short_slots() -> None:
    row = _row(sockets={"done": 5, "total": 7, "missing": "Head, Neck"})
    check = raider_checks(row, 3)["sockets"]
    assert check["detail"] == "5/7"
    assert check["tip"] == "Missing: Head, Neck"


def test_board_sorts_most_outstanding_first_and_cards_worst_first() -> None:
    clear = _row("Zed")
    also_clear = _row("Abe")
    one = _row("Bob", venomforged={"done": 4, "total": 5})
    worse = _row("Cara", venomforged={"done": 2, "total": 5})
    two = _row(
        "Ann",
        venomforged={"done": 3, "total": 5},
        upgrades={"upgrades_left": 4, "non_myth": 0, "non_myth_title": ""},
    )
    rows = [clear, two, worse, also_clear, one]
    cards = build_board(rows, 3)
    assert [r["raider"].character_name for r in rows] == [
        "Ann",
        "Cara",
        "Bob",
        "Abe",
        "Zed",
    ]
    venomforged = next(c for c in cards if c["key"] == "venomforged")
    assert [r["raider"].character_name for r in venomforged["missing"]] == [
        "Cara",
        "Ann",
        "Bob",
    ]
    assert venomforged["done_count"] == 2
    assert [item["text"] for item in two["outstanding"]] == [
        "Venomforged 3/5",
        "Upgrades 4 left",
    ]


def test_reset_countdown_days_and_hours() -> None:
    assert reset_countdown(datetime(2026, 11, 10, 8, 30, tzinfo=LONDON)) == "21 hours"
    assert (
        reset_countdown(datetime(2026, 11, 9, 5, 0, tzinfo=LONDON)) == "2 days 1 hour"
    )


def test_reset_countdown_right_after_reset_is_a_full_week() -> None:
    assert reset_countdown(datetime(2026, 11, 11, 6, 0, tzinfo=LONDON)) == "7 days"


def test_week_elapsed_percent_runs_from_reset_to_reset() -> None:
    assert week_elapsed_percent(datetime(2026, 11, 4, 6, 0, tzinfo=LONDON)) == 0
    assert week_elapsed_percent(datetime(2026, 11, 7, 18, 0, tzinfo=LONDON)) == 50
    assert week_elapsed_percent(datetime(2026, 11, 11, 5, 59, tzinfo=LONDON)) == 99
