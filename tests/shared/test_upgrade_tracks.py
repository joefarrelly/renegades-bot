from shared.upgrade_tracks import ItemUpgrade, item_upgrade, upgrade_summary

# Real bonus lists from Fazzbloom's/Elghouly's equipment on 2026-10-22.
MYTH_6_6 = [13334, 6652, 13690, 13698, 12854]
HERO_6_6 = [6652, 13691, 13697, 12846]
HERO_2_6 = [6652, 13334, 12842]
MYTH_VENOMFORGED = [6652, 13334, 13696, 12856]
HERO_VENOMFORGED = [6652, 13334, 12848]
CRAFTED_VENOMFORGED = [
    12214,
    13667,
    13852,
    12497,
    13751,
    14001,
    12693,
    8960,
    8793,
    13836,
]
CRAFTED = [12214, 13667, 12497, 13751, 14001, 8793, 13836]


def test_item_upgrade_decodes_track_and_steps_left() -> None:
    assert item_upgrade(MYTH_6_6) == ItemUpgrade("Myth", 0)
    assert item_upgrade(HERO_6_6) == ItemUpgrade("Hero", 0)
    assert item_upgrade(HERO_2_6) == ItemUpgrade("Hero", 4)


def test_venomforged_is_fully_upgraded_on_its_own_track() -> None:
    assert item_upgrade(MYTH_VENOMFORGED) == ItemUpgrade("Myth", 0)
    assert item_upgrade(HERO_VENOMFORGED) == ItemUpgrade("Hero", 0)


def test_crafted_and_unknown_items_have_no_upgrade() -> None:
    assert item_upgrade(CRAFTED) is None
    assert item_upgrade(CRAFTED_VENOMFORGED) is None
    assert item_upgrade([]) is None
    assert item_upgrade(None) is None


def test_upgrade_summary_sums_steps_and_lists_non_myth_excluding_crafted() -> None:
    summary = upgrade_summary(
        [
            ("head", MYTH_6_6),
            ("hands", HERO_2_6),
            ("finger2", HERO_VENOMFORGED),
            ("legs", [6652, 12851]),
            ("shoulder", CRAFTED),
            ("wrist", None),
        ]
    )
    assert summary == {
        "upgrades_left": 4 + 3,
        "non_myth": [("hands", "Hero"), ("finger2", "Hero")],
    }


def test_upgrade_summary_all_myth_and_maxed() -> None:
    assert upgrade_summary(
        [("head", MYTH_6_6), ("neck", MYTH_VENOMFORGED), ("back", CRAFTED)]
    ) == {"upgrades_left": 0, "non_myth": []}
