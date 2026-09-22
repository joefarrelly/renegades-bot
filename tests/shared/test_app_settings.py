from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.app_settings import get_app_settings, reset_vault_toggles_if_new_season
from shared.models import Expansion, Raider, Season


async def _toggled_raider_count(session: AsyncSession) -> int:
    """Count of raiders with vault_mplus_done/vault_fully_done/vault_crests_done set, anywhere
    in the table -- not scoped to a single test's own raiders. reset_vault_toggles_if_new_season()
    itself has no such scoping (it's a genuine reset-everyone side effect), and these tests run
    against the real dev Postgres (see tests/conftest.py), which can already have real
    officer-set toggles from actual /settings/ usage independent of any test. Tests below diff
    against this baseline rather than assuming the table starts empty.
    """
    return await session.scalar(
        select(func.count())
        .select_from(Raider)
        .where(
            or_(
                Raider.vault_mplus_done.is_(True),
                Raider.vault_fully_done.is_(True),
                Raider.vault_crests_done.is_(True),
            )
        )
    )


async def _make_season(session: AsyncSession, suffix: str) -> Season:
    expansion = Expansion(
        name=f"Test Expansion {suffix}", slug=f"test-expansion-{suffix}"
    )
    session.add(expansion)
    await session.flush()
    season = Season(
        expansion_id=expansion.id, name=f"Season {suffix}", slug=f"season-{suffix}"
    )
    session.add(season)
    await session.flush()
    return season


async def _make_raider(session: AsyncSession, suffix: str, **kwargs) -> Raider:
    raider = Raider(
        character_name=f"TestRaider{suffix}",
        realm_slug="argent-dawn",
        wow_class="Priest",
        role="healer",
        **kwargs,
    )
    session.add(raider)
    await session.flush()
    return raider


async def test_returns_zero_when_season_id_is_none(session: AsyncSession) -> None:
    assert await reset_vault_toggles_if_new_season(session, None) == 0


async def test_resets_toggled_raiders_on_first_run_for_a_new_season(
    session: AsyncSession,
) -> None:
    season = await _make_season(session, "a")
    baseline = await _toggled_raider_count(session)
    raider = await _make_raider(
        session,
        "a",
        vault_mplus_done=True,
        vault_fully_done=True,
        vault_crests_done=True,
    )

    count = await reset_vault_toggles_if_new_season(session, season.id)
    assert count == baseline + 1
    await session.refresh(raider)
    assert raider.vault_mplus_done is False
    assert raider.vault_fully_done is False
    assert raider.vault_crests_done is False

    settings = await get_app_settings(session)
    assert settings.vault_toggles_reset_season_id == season.id


async def test_does_not_reset_again_for_the_same_season(session: AsyncSession) -> None:
    season = await _make_season(session, "b")
    baseline = await _toggled_raider_count(session)
    raider = await _make_raider(
        session, "b", vault_mplus_done=True, vault_fully_done=False
    )

    first = await reset_vault_toggles_if_new_season(session, season.id)
    assert first == baseline + 1

    # Officer re-toggles it on after the auto-reset; a second sync for the *same* season must
    # not immediately wipe it out again.
    raider.vault_mplus_done = True
    await session.flush()

    second = await reset_vault_toggles_if_new_season(session, season.id)
    assert second == 0
    await session.refresh(raider)
    assert raider.vault_mplus_done is True


async def test_resets_again_when_season_changes(session: AsyncSession) -> None:
    season_one = await _make_season(session, "c1")
    season_two = await _make_season(session, "c2")
    raider = await _make_raider(
        session, "c", vault_mplus_done=False, vault_fully_done=False
    )

    await reset_vault_toggles_if_new_season(session, season_one.id)

    raider.vault_fully_done = True
    await session.flush()

    count = await reset_vault_toggles_if_new_season(session, season_two.id)
    assert count == 1
    await session.refresh(raider)
    assert raider.vault_fully_done is False

    settings = await get_app_settings(session)
    assert settings.vault_toggles_reset_season_id == season_two.id


async def test_resets_crests_done_toggle_on_its_own(session: AsyncSession) -> None:
    season = await _make_season(session, "e")
    baseline = await _toggled_raider_count(session)
    raider = await _make_raider(session, "e", vault_crests_done=True)

    count = await reset_vault_toggles_if_new_season(session, season.id)
    assert count == baseline + 1
    await session.refresh(raider)
    assert raider.vault_crests_done is False


async def test_leaves_untoggled_raiders_alone_and_still_updates_marker(
    session: AsyncSession,
) -> None:
    season = await _make_season(session, "d")
    baseline = await _toggled_raider_count(session)
    await _make_raider(session, "d", vault_mplus_done=False, vault_fully_done=False)

    count = await reset_vault_toggles_if_new_season(session, season.id)
    # This test's own raider wasn't toggled, so it doesn't add to the baseline count.
    assert count == baseline
    settings = await get_app_settings(session)
    assert settings.vault_toggles_reset_season_id == season.id
