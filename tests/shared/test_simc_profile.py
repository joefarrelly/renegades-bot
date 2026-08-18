from shared.simc_profile import build_simc_text, simc_addon_checksum, simc_slug


def test_simc_slug_lowercases_and_strips_punctuation() -> None:
    assert simc_slug("Night Elf") == "night_elf"
    assert simc_slug("Death Knight") == "death_knight"
    assert simc_slug("Zandalari Troll") == "zandalari_troll"


def test_simc_slug_strips_apostrophes() -> None:
    assert simc_slug("Dark Iron Dwarf's") == "dark_iron_dwarfs"


def test_simc_addon_checksum_is_stable_for_same_input() -> None:
    body = "some profile text\n"
    assert simc_addon_checksum(body) == simc_addon_checksum(body)


def test_simc_addon_checksum_collapses_doubled_pipes_before_hashing() -> None:
    # The in-game addon computes its checksum over the un-doubled-pipe form.
    assert simc_addon_checksum("a||b\n") == simc_addon_checksum("a|b\n")


def test_build_simc_text_includes_talent_string_when_present() -> None:
    profile = {
        "name": "Fazzmend",
        "class_name": "Priest",
        "level": 80,
        "race_name": "Night Elf",
    }
    items = [
        {
            "slot": "head",
            "item_id": 12345,
            "name": "Test Helm",
            "bonus_ids": [1, 2],
            "gem_ids": [3],
            "enchant_id": 99,
        }
    ]
    text = build_simc_text(
        profile, items, "argent-dawn", "eu", "Holy Priest", "abc123talents"
    )
    assert "talents=abc123talents" in text
    assert 'priest="Fazzmend"' in text
    assert "level=80" in text
    assert "race=night_elf" in text
    assert "region=eu" in text
    assert "server=argent_dawn" in text
    assert "head=,id=12345,enchant_id=99,gem_id=3,bonus_id=1/2" in text
    assert text.endswith(simc_addon_checksum(text.rsplit("# Checksum:", 1)[0]))


def test_build_simc_text_falls_back_when_no_talent_preset() -> None:
    profile = {
        "name": "Fazzmend",
        "class_name": "Priest",
        "level": 80,
        "race_name": "Night Elf",
    }
    text = build_simc_text(profile, [], "argent-dawn", "eu", "Holy Priest", None)
    assert "talents=" not in text.split("# talents=")[0]
    assert "# talents=" in text
    assert "No talent preset configured" in text


def test_build_simc_text_uses_unseparated_class_token_for_compound_class_names() -> (
    None
):
    # Confirmed against a real in-game SimC-addon export: SimC's own class identifier has no
    # separator at all ("demonhunter"), unlike simc_slug()'s general underscore convention.
    profile = {
        "name": "Magrao",
        "class_name": "Demon Hunter",
        "level": 80,
        "race_name": "Void Elf",
    }
    text = build_simc_text(profile, [], "shattered-hand", "eu", "Havoc", None)
    assert 'demonhunter="Magrao"' in text


def test_build_simc_text_omits_optional_item_fields_when_absent() -> None:
    profile = {
        "name": "Fazzmend",
        "class_name": "Mage",
        "level": 80,
        "race_name": "Human",
    }
    items = [
        {
            "slot": "neck",
            "item_id": 555,
            "name": "Plain Necklace",
            "bonus_ids": [],
            "gem_ids": [],
            "enchant_id": None,
        }
    ]
    text = build_simc_text(profile, items, "argent-dawn", "eu", "Frost Mage", "talents")
    assert "neck=,id=555" in text
    assert "enchant_id" not in text.split("neck=")[1].split("\n")[0]
