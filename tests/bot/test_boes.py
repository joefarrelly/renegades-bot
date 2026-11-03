from bot.cogs.boes import (
    EMBED_DESCRIPTION_LIMIT,
    deposited_embed,
    looted_embed,
    outstanding_embed,
    paid_embed,
    sold_embed,
)
from shared.models import BoeItem, Raider


def _boe(**overrides) -> BoeItem:
    fields = {
        "difficulty": "Heroic",
        "armour_type": "plate",
        "slot": "chest",
        "sale_amount": 1_000_000,
        "gold_traded": False,
        "guild_cut_deposited": False,
        "raider": Raider(character_name="Magraum"),
    }
    fields.update(overrides)
    return BoeItem(**fields)


def test_looted_embed_title_cases_item_but_keeps_boe() -> None:
    assert looted_embed(_boe()).title == "Heroic Plate Chest BoE logged"


def test_misc_armour_type_is_left_out_of_the_title() -> None:
    boe = _boe(armour_type="misc", slot="trinket")
    assert looted_embed(boe).title == "Heroic Trinket BoE logged"


def test_sold_embed_shows_sale_price_and_player_cut() -> None:
    embed = sold_embed(_boe())
    assert embed.title == "Heroic Plate Chest BoE sold"
    assert embed.description == "Sold for 1,000,000g. You will receive 200,000g."


def test_paid_embed_shows_player_cut() -> None:
    embed = paid_embed(_boe())
    assert embed.title == "Heroic Plate Chest BoE cut paid"
    assert embed.description == "Your 200,000g cut has been traded to you in game."


def test_deposited_embed_shows_raider_item_and_guild_cut() -> None:
    embed = deposited_embed(_boe())
    assert embed.title == "Heroic Plate Chest BoE guild cut deposited"
    assert embed.description == "Deposited 800,000g into the guild bank for Magraum."


def test_outstanding_embed_lists_only_unpaid_legs() -> None:
    embed = outstanding_embed([_boe(gold_traded=True)])
    assert embed.title == "\U0001fa99 Outstanding BoE payouts (1)"
    assert embed.description == (
        "**Magraum**: Heroic Plate Chest BoE (sold **1,000,000g**)\n"
        "🔸 deposit 800,000g to gbank"
    )


def test_outstanding_embed_truncates_past_discord_limit_with_more_count() -> None:
    outstanding = [_boe() for _ in range(100)]
    embed = outstanding_embed(outstanding)
    assert embed.title == "\U0001fa99 Outstanding BoE payouts (100)"
    assert embed.description is not None
    assert len(embed.description) <= EMBED_DESCRIPTION_LIMIT
    shown = embed.description.count("**Magraum**")
    assert embed.description.endswith(f"+{100 - shown} more on /boes/")


def test_outstanding_embed_last_block_needs_no_more_line_reserve() -> None:
    block_len = len(outstanding_embed([_boe()]).description or "")
    # Exactly enough blocks to fill the limit: all must show, with no "+N more" line.
    count = (EMBED_DESCRIPTION_LIMIT + 2) // (block_len + 2)
    embed = outstanding_embed([_boe() for _ in range(count)])
    assert embed.description is not None
    assert embed.description.count("**Magraum**") == count
    assert "more on /boes/" not in embed.description
