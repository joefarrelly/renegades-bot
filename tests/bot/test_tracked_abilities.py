from sqlalchemy.ext.asyncio import AsyncSession

from bot.tracked_abilities import (
    ExportedAbility,
    backfill_tracked_abilities,
    defensive_buff_names,
    defensive_buffs_filter_expression,
    load_tracked_abilities,
    lookup_exported_ability_id,
    lookup_exported_cooldown,
    lookup_exported_icon,
    parse_cooldown_export,
    store_cooldown_export,
)
from shared.models import AbilityCooldownExport, TrackedAbility

TRACKED = [
    {"name": "Icebound Fortitude", "wow_class": "Death Knight", "kind": "defensive"},
    {"name": "Power Word: Shield", "wow_class": "Priest", "kind": "external"},
    {"name": "Aura Mastery", "wow_class": "Paladin", "kind": "raid"},
]


def test_defensive_buff_names_excludes_raid_kind() -> None:
    names = defensive_buff_names(TRACKED)
    assert names == {"Icebound Fortitude", "Power Word: Shield"}


def test_defensive_buffs_filter_expression_is_sorted_and_quoted() -> None:
    expr = defensive_buffs_filter_expression(TRACKED)
    assert expr == 'ability.name in ("Icebound Fortitude", "Power Word: Shield")'


def test_parse_cooldown_export_extracts_entries() -> None:
    text = """
    RenegadesExportDB = {
        [48792] = {name = "Icebound Fortitude", cooldown = 180, class = "Death Knight", spec = "Blood"},
        [55233] = {name = "Vampiric Blood", cooldown = 90, class = "Death Knight", spec = "Blood"},
    }
    """
    result = parse_cooldown_export(text)
    assert set(result) == {48792, 55233}
    assert result[48792] == ExportedAbility(
        name="Icebound Fortitude",
        cooldown_seconds=180,
        ability_id=48792,
        class_name="Death Knight",
        spec_name="Blood",
    )


def test_parse_cooldown_export_empty_text_returns_empty_dict() -> None:
    assert parse_cooldown_export("RenegadesExportDB = {}") == {}


async def test_load_tracked_abilities(session: AsyncSession) -> None:
    session.add(
        TrackedAbility(
            name="Test Cooldown",
            wow_class="Mage",
            kind="defensive",
            cooldown_seconds=60,
        )
    )
    await session.flush()
    loaded = await load_tracked_abilities(session)
    assert any(
        a["name"] == "Test Cooldown" and a["wow_class"] == "Mage" for a in loaded
    )


async def test_store_cooldown_export_inserts_new_row(session: AsyncSession) -> None:
    abilities = {
        99999: ExportedAbility(
            name="Made Up Ability",
            cooldown_seconds=45,
            ability_id=99999,
            class_name="Warrior",
            spec_name="Fury",
        )
    }
    await store_cooldown_export(session, abilities)
    await session.flush()
    row = await session.get(AbilityCooldownExport, 99999)
    assert row is not None
    assert row.name == "Made Up Ability"
    assert row.cooldown_seconds == 45


async def test_store_cooldown_export_updates_existing_without_erasing_icon(
    session: AsyncSession,
) -> None:
    session.add(
        AbilityCooldownExport(
            ability_id=88888,
            name="Old Name",
            cooldown_seconds=30,
            class_name="Rogue",
            spec_name="Outlaw",
            icon="existing_icon.jpg",
        )
    )
    await session.flush()

    abilities = {
        88888: ExportedAbility(
            name="New Name",
            cooldown_seconds=60,
            ability_id=88888,
            class_name="Rogue",
            spec_name="Outlaw",
            icon=None,
        )
    }
    await store_cooldown_export(session, abilities)
    await session.flush()
    row = await session.get(AbilityCooldownExport, 88888)
    assert row.name == "New Name"
    assert row.cooldown_seconds == 60
    assert (
        row.icon == "existing_icon.jpg"
    )  # not clobbered since the new upload has no icon


async def test_lookup_exported_cooldown_ability_id_icon(session: AsyncSession) -> None:
    session.add(
        AbilityCooldownExport(
            ability_id=77777,
            name="Lookup Test Ability",
            cooldown_seconds=120,
            class_name="Hunter",
            spec_name="Marksmanship",
            icon="lookup.jpg",
        )
    )
    await session.flush()

    assert await lookup_exported_cooldown(session, "Lookup Test Ability") == 120
    assert await lookup_exported_ability_id(session, "Lookup Test Ability") == 77777
    assert await lookup_exported_icon(session, "Lookup Test Ability") == "lookup.jpg"
    assert await lookup_exported_cooldown(session, "Nonexistent Ability") is None


async def test_backfill_tracked_abilities_fills_missing_fields_only(
    session: AsyncSession,
) -> None:
    session.add(
        AbilityCooldownExport(
            ability_id=66666,
            name="Backfill Target",
            cooldown_seconds=90,
            class_name="Shaman",
            spec_name="Restoration",
            icon="backfill.jpg",
        )
    )
    ability = TrackedAbility(
        name="Backfill Target",
        wow_class="Shaman",
        kind="defensive",
        cooldown_seconds=None,
        ability_id=None,
        icon=None,
    )
    session.add(ability)
    await session.flush()

    updated = await backfill_tracked_abilities(session)
    assert "Backfill Target" in updated
    assert ability.cooldown_seconds == 90
    assert ability.ability_id == 66666
    assert ability.icon == "backfill.jpg"


async def test_backfill_tracked_abilities_does_not_clobber_existing_ability_id(
    session: AsyncSession,
) -> None:
    session.add(
        AbilityCooldownExport(
            ability_id=55555,
            name="Do Not Clobber",
            cooldown_seconds=90,
            class_name="Shaman",
            spec_name="Restoration",
        )
    )
    ability = TrackedAbility(
        name="Do Not Clobber",
        wow_class="Shaman",
        kind="defensive",
        cooldown_seconds=90,
        ability_id=11111,  # already resolved from a real cast event -- more authoritative
        icon=None,
    )
    session.add(ability)
    await session.flush()

    await backfill_tracked_abilities(session)
    assert ability.ability_id == 11111
