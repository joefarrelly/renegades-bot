from bot.cogs.vault_reminders import _reminder_embed, _reminder_message
from shared.models import AppSetting, Raider, WeeklyVault

DEFAULT_MPLUS_MESSAGE = (
    "Just a friendly reminder: you don't currently have all "
    "{mplus_slots_required} Mythic+ vault slots filled at a +10 or higher this week "
    "({mplus_done}/{mplus_required} qualifying runs)."
)
DEFAULT_OPTIONS_MESSAGE = (
    "Just a friendly reminder: you don't currently have "
    "{options_target} vault options this week."
)
DEFAULT_CREST_MESSAGE = "You're missing {myth_missing} Myth Track crests this week."


def _settings(**overrides) -> AppSetting:
    defaults = {
        "vault_mplus_slots_required": 3,
        "vault_mplus_reminder_message": DEFAULT_MPLUS_MESSAGE,
        "vault_options_reminder_message": DEFAULT_OPTIONS_MESSAGE,
        "vault_crest_reminder_message": DEFAULT_CREST_MESSAGE,
    }
    defaults.update(overrides)
    return AppSetting(**defaults)


def _runs(*levels: int) -> list[dict]:
    return [{"dungeon_name": "Test Dungeon", "keystone_level": lvl} for lvl in levels]


def test_fully_done_raider_gets_no_reminder() -> None:
    raider = Raider(vault_fully_done=True, vault_mplus_done=False)
    vault = WeeklyVault(mplus_runs=[])
    assert _reminder_message(raider, vault, _settings()) is None


def test_untoggled_raider_below_bar_gets_mplus_message_with_live_counts() -> None:
    raider = Raider(vault_fully_done=False, vault_mplus_done=False)
    vault = WeeklyVault(mplus_runs=_runs(10, 10, 15))
    message = _reminder_message(raider, vault, _settings())
    assert message == (
        "Just a friendly reminder: you don't currently have all 3 Mythic+ vault "
        "slots filled at a +10 or higher this week (3/8 qualifying runs)."
    )


def test_untoggled_raider_meeting_bar_gets_no_reminder() -> None:
    raider = Raider(vault_fully_done=False, vault_mplus_done=False)
    vault = WeeklyVault(mplus_runs=_runs(*([10] * 8)))
    assert _reminder_message(raider, vault, _settings()) is None


def test_lowering_slots_required_relaxes_the_default_check() -> None:
    raider = Raider(vault_fully_done=False, vault_mplus_done=False)
    vault = WeeklyVault(mplus_runs=_runs(10, 10, 10, 10))
    assert (
        _reminder_message(raider, vault, _settings(vault_mplus_slots_required=2))
        is None
    )


def test_slots_required_off_means_no_untoggled_raider_is_reminded() -> None:
    raider = Raider(vault_fully_done=False, vault_mplus_done=False)
    vault = WeeklyVault(mplus_runs=[])
    assert (
        _reminder_message(raider, vault, _settings(vault_mplus_slots_required=0))
        is None
    )


def test_mplus_done_toggle_switches_to_options_message() -> None:
    raider = Raider(vault_fully_done=False, vault_mplus_done=True)
    vault = WeeklyVault(
        raid_kills=[],
        mplus_runs=[],
        world_clears=None,
        prey_clears=None,
        weekly_quest_clears=None,
        haranir_clears=None,
        abundance_clears=None,
        fortify_clears=None,
        special_assignment_clears=None,
        stormarion_clears=None,
        purging_the_vaults_clears=None,
    )
    message = _reminder_message(raider, vault, _settings())
    assert message == (
        "Just a friendly reminder: you don't currently have 3 vault options this week."
    )


def _field_values(embed) -> list[tuple[str, str]]:
    return [(field.name, field.value) for field in embed.fields]


def test_options_reminder_embed_shows_message_and_next_threshold_per_row() -> None:
    raider = Raider(vault_fully_done=False, vault_mplus_done=True)
    vault = WeeklyVault(
        raid_kills=[{"boss": "A", "difficulty": "MYTHIC"}],
        mplus_runs=[],
        dungeon_clears=[],
        world_clears=[{"delve": "Test Delve", "count": 7}],
    )
    message = _reminder_message(raider, vault, _settings())
    assert message is not None
    embed = _reminder_embed(raider, vault, _settings(), message)
    assert embed.description == message
    assert _field_values(embed) == [
        ("Raid", "⬜ ⬜ ⬜\n1/2 to next slot"),
        ("Dungeon", "⬜ ⬜ ⬜\n0/1 to next slot"),
        ("World", "\U0001f7e9 \U0001f7e9 ⬜\n7/8 to next slot"),
    ]
    assert embed.footer.text is not None
    assert "Zone Events" in embed.footer.text


def test_options_reminder_with_crest_message_keeps_progress_fields() -> None:
    raider = Raider(vault_fully_done=False, vault_mplus_done=True)
    vault = WeeklyVault(
        raid_kills=[],
        mplus_runs=[],
        dungeon_clears=[],
        world_clears=[{"delve": "Test Delve", "count": 3}],
        myth_crests_earned=100,
    )
    message = _reminder_message(raider, vault, _settings(), season_week=1)
    assert message == (
        "Just a friendly reminder: you don't currently have 3 vault options this week. "
        "You're missing 50 Myth Track crests this week."
    )
    embed = _reminder_embed(raider, vault, _settings(), message)
    assert [name for name, _ in _field_values(embed)] == ["Raid", "Dungeon", "World"]


def test_mplus_reminder_embed_has_no_progress_fields() -> None:
    raider = Raider(vault_fully_done=False, vault_mplus_done=False)
    vault = WeeklyVault(mplus_runs=_runs(10))
    message = _reminder_message(raider, vault, _settings())
    assert message is not None
    embed = _reminder_embed(raider, vault, _settings(), message)
    assert embed.description == message
    assert embed.fields == []
    assert embed.footer.text is None


def test_crest_only_reminder_for_options_raider_has_no_progress_fields() -> None:
    raider = Raider(vault_fully_done=False, vault_mplus_done=True)
    vault = WeeklyVault(
        raid_kills=[],
        mplus_runs=[],
        dungeon_clears=[],
        world_clears=[{"delve": "Test Delve", "count": 8}],
        myth_crests_earned=100,
    )
    message = _reminder_message(raider, vault, _settings(), season_week=1)
    assert message == "You're missing 50 Myth Track crests this week."
    assert _reminder_embed(raider, vault, _settings(), message).fields == []


def test_mplus_done_toggle_with_enough_options_gets_no_reminder() -> None:
    raider = Raider(vault_fully_done=False, vault_mplus_done=True)
    vault = WeeklyVault(
        raid_kills=[1, 2, 3, 4, 5, 6],
        mplus_runs=[],
        world_clears=None,
        prey_clears=None,
        weekly_quest_clears=None,
        haranir_clears=None,
        abundance_clears=None,
        fortify_clears=None,
        special_assignment_clears=None,
        stormarion_clears=None,
        purging_the_vaults_clears=None,
    )
    assert _reminder_message(raider, vault, _settings()) is None


def test_fully_done_raider_still_gets_crest_message_if_missing_crests() -> None:
    raider = Raider(vault_fully_done=True, vault_mplus_done=False)
    vault = WeeklyVault(mplus_runs=[], myth_crests_earned=100)
    message = _reminder_message(raider, vault, _settings(), season_week=1)
    assert message == "You're missing 50 Myth Track crests this week."


def test_untoggled_raider_below_bar_gets_combined_vault_and_crest_message() -> None:
    raider = Raider(vault_fully_done=False, vault_mplus_done=False)
    vault = WeeklyVault(mplus_runs=_runs(10, 10, 15), myth_crests_earned=100)
    message = _reminder_message(raider, vault, _settings(), season_week=1)
    assert message == (
        "Just a friendly reminder: you don't currently have all 3 Mythic+ vault "
        "slots filled at a +10 or higher this week (3/8 qualifying runs). "
        "You're missing 50 Myth Track crests this week."
    )


def test_crest_message_omitted_when_season_week_unknown() -> None:
    raider = Raider(vault_fully_done=True, vault_mplus_done=False)
    vault = WeeklyVault(mplus_runs=[], myth_crests_earned=100)
    assert _reminder_message(raider, vault, _settings()) is None


def test_crest_message_omitted_when_capped() -> None:
    raider = Raider(vault_fully_done=True, vault_mplus_done=False)
    vault = WeeklyVault(mplus_runs=[], myth_crests_earned=150)
    assert _reminder_message(raider, vault, _settings(), season_week=1) is None


def test_crests_done_toggle_suppresses_crest_message_even_if_missing() -> None:
    raider = Raider(
        vault_fully_done=True, vault_mplus_done=False, vault_crests_done=True
    )
    vault = WeeklyVault(mplus_runs=[], myth_crests_earned=100)
    assert _reminder_message(raider, vault, _settings(), season_week=1) is None


def test_crests_done_toggle_does_not_suppress_vault_slot_message() -> None:
    raider = Raider(
        vault_fully_done=False, vault_mplus_done=False, vault_crests_done=True
    )
    vault = WeeklyVault(mplus_runs=_runs(10, 10, 15), myth_crests_earned=100)
    message = _reminder_message(raider, vault, _settings(), season_week=1)
    assert message == (
        "Just a friendly reminder: you don't currently have all 3 Mythic+ vault "
        "slots filled at a +10 or higher this week (3/8 qualifying runs)."
    )


def test_custom_message_template_is_honored() -> None:
    raider = Raider(vault_fully_done=False, vault_mplus_done=False)
    vault = WeeklyVault(mplus_runs=[])
    message = _reminder_message(
        raider,
        vault,
        _settings(
            vault_mplus_reminder_message="Need {mplus_required}, have {mplus_done}."
        ),
    )
    assert message == "Need 8, have 0."


def test_crest_message_omitted_once_crests_are_uncapped() -> None:
    raider = Raider(vault_fully_done=True, vault_mplus_done=False)
    vault = WeeklyVault(mplus_runs=[], myth_crests_earned=100)
    assert (
        _reminder_message(
            raider, vault, _settings(), season_week=1, crests_uncapped=True
        )
        is None
    )


def test_uncapped_crests_do_not_suppress_vault_slot_message() -> None:
    raider = Raider(vault_fully_done=False, vault_mplus_done=False)
    vault = WeeklyVault(mplus_runs=_runs(10, 10, 15), myth_crests_earned=100)
    message = _reminder_message(
        raider, vault, _settings(), season_week=1, crests_uncapped=True
    )
    assert message is not None
    assert "Myth Track crests" not in message


def test_reminder_embed_title_links_to_public_vault_page() -> None:
    raider = Raider(vault_fully_done=False, vault_mplus_done=False)
    vault = WeeklyVault(mplus_runs=[])
    embed = _reminder_embed(raider, vault, _settings(), "message")
    assert embed.url is not None
    assert embed.url.endswith("/vault/")
