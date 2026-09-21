from bot.blizzard import crest_totals_from_statistics, delve_clears_from_statistics


def _stat(name: str, quantity: float, **extra) -> dict:
    return {"id": 1, "name": name, "quantity": quantity, **extra}


def test_crest_totals_reads_hero_and_myth_from_character_category() -> None:
    statistics = {
        "categories": [
            {
                "name": "Character",
                "statistics": [
                    _stat("Adventurer Mistcrests earned", 575.0),
                    _stat("Hero Mistcrests earned", 580.0),
                    _stat("Myth Mistcrests earned", 550.0),
                ],
            }
        ]
    }
    assert crest_totals_from_statistics(statistics) == {"hero": 580, "myth": 550}


def test_crest_totals_finds_stat_nested_in_subcategory() -> None:
    statistics = {
        "categories": [
            {
                "name": "Other",
                "sub_categories": [
                    {
                        "name": "Deep",
                        "statistics": [_stat("Myth Mistcrests earned", 12.0)],
                    }
                ],
            }
        ]
    }
    assert crest_totals_from_statistics(statistics) == {"myth": 12}


def test_crest_totals_ignores_previous_seasons_and_lookalike_stats() -> None:
    statistics = {
        "categories": [
            {
                "name": "Legacy",
                "statistics": [
                    _stat("Myth Dawncrests earned", 1732.0),
                    _stat("Gilded Ethereal Crests earned", 1790.0),
                    _stat(
                        "Kur'talos Ravencrest defeats (Mythic Black Rook Hold)", 94.0
                    ),
                ],
            }
        ]
    }
    assert crest_totals_from_statistics(statistics) == {}


def test_crest_totals_omits_missing_stat_so_caller_can_tell_unknown_from_zero() -> None:
    statistics = {
        "categories": [
            {"name": "Character", "statistics": [_stat("Hero Mistcrests earned", 0.0)]}
        ]
    }
    assert crest_totals_from_statistics(statistics) == {"hero": 0}


def test_crest_totals_empty_response_after_failed_fetch() -> None:
    assert crest_totals_from_statistics({}) == {}


def test_delve_clears_uses_newest_expansion_and_drops_meta_stat() -> None:
    statistics = {
        "categories": [
            {
                "name": "Delves",
                "sub_categories": [
                    {"name": "The War Within", "statistics": [_stat("Old Delve", 9.0)]},
                    {
                        "name": "Midnight",
                        "statistics": [
                            _stat("Fungal Folly", 22.0),
                            _stat("Delve completed the most", 22.0, description="meta"),
                        ],
                    },
                ],
            }
        ]
    }
    assert delve_clears_from_statistics(statistics) == [
        {"name": "Fungal Folly", "quantity": 22}
    ]


def test_delve_clears_empty_when_no_delves_category() -> None:
    assert delve_clears_from_statistics({"categories": []}) == []
    assert delve_clears_from_statistics({}) == []
