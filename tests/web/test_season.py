from sqlalchemy.ext.asyncio import AsyncSession

from shared.models import Expansion, Season, Tier
from shared.vault import current_week_start
from web.season import resolve_season


async def _make_expansion(session: AsyncSession, suffix: str) -> Expansion:
    expansion = Expansion(
        name=f"Test Expansion {suffix}", slug=f"test-expansion-{suffix}"
    )
    session.add(expansion)
    await session.flush()
    return expansion


async def _make_tier(
    session: AsyncSession, expansion: Expansion, season: Season, suffix: str
) -> Tier:
    tier = Tier(
        expansion_id=expansion.id,
        name=f"Test Raid {suffix}",
        slug=f"test-raid-{suffix}",
        season_id=season.id,
    )
    session.add(tier)
    await session.flush()
    return tier


async def test_season_with_no_tiers_is_not_selectable(session: AsyncSession) -> None:
    # This fixture runs against the real, shared dev DB (rolled back per test), which already
    # has real Tier/Season rows -- so `all_seasons` is never empty here. What's actually under
    # test is that a season with zero tiers of its own doesn't show up as selectable.
    expansion = await _make_expansion(session, "empty")
    season = Season(
        expansion_id=expansion.id,
        name="Season With No Raids",
        slug="season-with-no-raids",
    )
    session.add(season)
    await session.flush()

    all_seasons, _resolved = await resolve_season(session, None, None)
    assert season.id not in {s.id for s in all_seasons}


async def test_requested_season_is_returned_when_it_exists(
    session: AsyncSession,
) -> None:
    expansion = await _make_expansion(session, "req")
    season = Season(
        expansion_id=expansion.id, name="Requested Season", slug="requested-season"
    )
    session.add(season)
    await session.flush()
    await _make_tier(session, expansion, season, "req")

    all_seasons, resolved = await resolve_season(
        session, expansion.slug, "requested-season"
    )
    assert resolved.id == season.id
    assert season.id in {s.id for s in all_seasons}


async def test_falls_back_to_current_season_when_requested_is_unknown(
    session: AsyncSession,
) -> None:
    expansion = await _make_expansion(session, "fallback")
    live_season = Season(
        expansion_id=expansion.id,
        name="Live Season",
        slug="live-season",
        # The current reset week's Wednesday, not a fixed past date: current_season() compares
        # against current_week_start(), not a bare calendar date (see shared/season_resolution.py),
        # so this is the latest date guaranteed to already count as "started" right now -- and
        # this repo's shared dev DB already has real Season rows, so it also needs to be at least
        # as recent as any of those to be picked.
        preseason_start_date=current_week_start(),
    )
    session.add(live_season)
    await session.flush()
    await _make_tier(session, expansion, live_season, "fallback")

    all_seasons, resolved = await resolve_season(
        session, expansion.slug, "nonexistent-season-slug"
    )
    assert resolved.id == live_season.id
    assert "nonexistent-season-slug" not in {s.slug for s in all_seasons}


async def test_none_requested_defaults_to_current_season(session: AsyncSession) -> None:
    expansion = await _make_expansion(session, "none-req")
    live_season = Season(
        expansion_id=expansion.id,
        name="Default Season",
        slug="default-season",
        preseason_start_date=current_week_start(),
    )
    session.add(live_season)
    await session.flush()
    await _make_tier(session, expansion, live_season, "none-req")

    all_seasons, resolved = await resolve_season(session, None, None)
    assert resolved.id == live_season.id
