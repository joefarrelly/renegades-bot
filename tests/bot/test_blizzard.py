import httpx

from bot.blizzard import (
    crest_totals_from_statistics,
    delve_clears_from_statistics,
    fetch_character_equipment_full,
)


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
    per_delve = [
        c
        for c in delve_clears_from_statistics(statistics)
        if c["name"] not in {"Kindo'jan's Labyrinth delves", "Kindo'jan kills"}
    ]
    assert per_delve == [{"name": "Fungal Folly", "quantity": 22}]


def _labyrinth_statistics(total_delves: float, kindojan_kills: float) -> dict:
    return {
        "categories": [
            {
                "name": "Delves",
                "statistics": [
                    _stat("Total delves completed", total_delves),
                    _stat("Total Kindo'jan's Labyrinth Chambers completed", 12.0),
                    _stat("Total Kindo'jan Kills", kindojan_kills),
                ],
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


def test_delve_clears_labyrinth_is_total_minus_every_expansions_per_delve_stats() -> (
    None
):
    # 9 TWW + 22 Midnight per-delve clears; the other 4 completions have no per-delve stat.
    clears = delve_clears_from_statistics(_labyrinth_statistics(35.0, 1.0))
    assert clears == [
        {"name": "Fungal Folly", "quantity": 22},
        {"name": "Kindo'jan's Labyrinth delves", "quantity": 4},
        {"name": "Kindo'jan kills", "quantity": 1},
    ]


def test_delve_clears_labyrinth_zero_when_never_entered() -> None:
    statistics = _labyrinth_statistics(31.0, 0.0)
    clears = {
        c["name"]: c["quantity"] for c in delve_clears_from_statistics(statistics)
    }
    assert clears["Kindo'jan's Labyrinth delves"] == 0
    assert clears["Kindo'jan kills"] == 0


def test_delve_clears_labyrinth_clamped_when_total_stat_missing() -> None:
    statistics = _labyrinth_statistics(0.0, 0.0)
    statistics["categories"][0]["statistics"] = []
    clears = {
        c["name"]: c["quantity"] for c in delve_clears_from_statistics(statistics)
    }
    assert clears["Kindo'jan's Labyrinth delves"] == 0


def test_delve_clears_empty_when_no_delves_category() -> None:
    assert delve_clears_from_statistics({"categories": []}) == []
    assert delve_clears_from_statistics({}) == []


def _equipped(slot: str, display_string: str | None) -> dict:
    entry = {
        "slot": {"type": slot},
        "item": {"id": 1},
        "name": "Item",
        "level": {"value": 340},
    }
    if display_string is not None:
        entry["name_description"] = {"display_string": display_string}
    return entry


async def test_equipment_venomforged_read_from_item_subtitle() -> None:
    payload = {
        "equipped_items": [
            _equipped("MAIN_HAND", "Heroic Ascendant Venomforged: Myth"),
            _equipped("OFF_HAND", "Tidal Crafted Ascendant Venomforged"),
            _equipped("NECK", "Heroic Venomcursed"),
            _equipped("TRINKET_1", "Mythic"),
            _equipped("TRINKET_2", None),
        ]
    }
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
    )
    items = await fetch_character_equipment_full(client, "token", "realm", "Name")
    assert {item["slot"]: item["venomforged"] for item in items} == {
        "MAIN_HAND": True,
        "OFF_HAND": True,
        "NECK": False,
        "TRINKET_1": False,
        "TRINKET_2": False,
    }


async def test_equipment_socket_count_includes_empty_sockets() -> None:
    neck = _equipped("NECK", None)
    neck["sockets"] = [{"item": {"id": 5}}, {"socket_type": {"type": "PRISMATIC"}}]
    payload = {"equipped_items": [neck, _equipped("HEAD", None)]}
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
    )
    items = await fetch_character_equipment_full(client, "token", "realm", "Name")
    assert {item["slot"]: item["socket_count"] for item in items} == {
        "NECK": 2,
        "HEAD": 0,
    }
    assert items[0]["gem_ids"] == [5]
