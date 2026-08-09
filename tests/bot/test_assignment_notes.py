import pytest

from bot.assignment_notes import parse_assignment_note


def test_parses_basic_record_with_spell_id() -> None:
    raw = "EncounterID:123;Difficulty:5;Name:Midnight;time:16;ph:1;tag:Grimaniel;spellid:359816;"
    records = parse_assignment_note(raw)
    assert records == [
        {
            "time": 16,
            "phase": 1,
            "boss_spell_id": None,
            "player": "Grimaniel",
            "spell_id": 359816,
            "text": None,
        }
    ]


def test_parses_freeform_text_record() -> None:
    raw = "EncounterID:1;Name:X;time:5;ph:1;tag:everyone;text:Personals;"
    records = parse_assignment_note(raw)
    assert records[0]["player"] == "everyone"
    assert records[0]["text"] == "Personals"
    assert records[0]["spell_id"] is None


def test_parses_boss_spell_field() -> None:
    raw = "Name:X;time:10;ph:2;bossSpell:999;tag:Someone;spellid:111;"
    records = parse_assignment_note(raw)
    assert records[0]["boss_spell_id"] == 999


def test_handles_name_glued_onto_first_time_record() -> None:
    # The header's Name value sometimes has no ';' separator before the first record.
    raw = "EncounterID:1;Difficulty:5;Name:Midnighttime:1;ph:1;tag:Grimaniel;spellid:1;"
    records = parse_assignment_note(raw)
    assert len(records) == 1
    assert records[0]["time"] == 1
    assert records[0]["player"] == "Grimaniel"


def test_parses_multiple_records_in_order() -> None:
    raw = "Name:X;time:1;ph:1;tag:A;spellid:1;time:2;ph:1;tag:B;spellid:2;"
    records = parse_assignment_note(raw)
    assert [r["player"] for r in records] == ["A", "B"]
    assert [r["time"] for r in records] == [1, 2]


def test_raises_on_no_records_found() -> None:
    with pytest.raises(ValueError):
        parse_assignment_note("EncounterID:1;Difficulty:5;Name:Empty raid;")


def test_ignores_non_integer_int_field_value() -> None:
    # A malformed 'ph' value is skipped rather than raising; the record's other fields still parse.
    raw = "Name:X;time:1;ph:notanumber;tag:A;spellid:1;"
    records = parse_assignment_note(raw)
    assert records[0]["time"] == 1
    assert records[0]["phase"] is None
