from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from shared.models import Expansion, Season
from shared.season_resolution import current_season

UTC = ZoneInfo("UTC")


async def _make_expansion(session: AsyncSession) -> Expansion:
    expansion = Expansion(name="Test Expansion", slug=f"test-expansion-{id(session)}")
    session.add(expansion)
    await session.flush()
    return expansion


async def test_stays_on_old_season_at_utc_midnight_on_switchover_day(
    session: AsyncSession,
) -> None:
    """Midnight UTC on the switchover Wednesday is already the right calendar date, but still
    4-5 hours before the real London reset -- guards against the bug this replaced, where
    comparing bare calendar dates flipped the season hours too early.
    """
    expansion = await _make_expansion(session)
    season1 = Season(expansion_id=expansion.id, name="Season 1", slug="season-1")
    season2 = Season(
        expansion_id=expansion.id,
        name="Season 2",
        slug="season-2",
        preseason_start_date=date(2000, 8, 9),
    )
    session.add_all([season1, season2])
    await session.flush()

    midnight_utc = datetime(2000, 8, 9, 0, 0, tzinfo=UTC)
    result = await current_season(session, now=midnight_utc)
    assert result.id == season1.id


async def test_switches_at_bst_reset_boundary(session: AsyncSession) -> None:
    """BST (summer): the Wed 6am London reset is 5am UTC."""
    expansion = await _make_expansion(session)
    season1 = Season(expansion_id=expansion.id, name="Season 1", slug="season-1")
    season2 = Season(
        expansion_id=expansion.id,
        name="Season 2",
        slug="season-2",
        preseason_start_date=date(2000, 8, 9),
    )
    session.add_all([season1, season2])
    await session.flush()

    just_before_reset = datetime(2000, 8, 9, 4, 59, tzinfo=UTC)
    assert (await current_season(session, now=just_before_reset)).id == season1.id

    at_reset = datetime(2000, 8, 9, 5, 0, tzinfo=UTC)
    assert (await current_season(session, now=at_reset)).id == season2.id


async def test_switches_at_gmt_reset_boundary(session: AsyncSession) -> None:
    """GMT (winter): the Wed 6am London reset is 6am UTC -- one hour later than the BST case,
    confirming the boundary tracks Europe/London local time rather than a fixed UTC offset.
    """
    expansion = await _make_expansion(session)
    season1 = Season(expansion_id=expansion.id, name="Season 1", slug="season-1")
    season2 = Season(
        expansion_id=expansion.id,
        name="Season 2",
        slug="season-2",
        preseason_start_date=date(2000, 1, 5),
    )
    session.add_all([season1, season2])
    await session.flush()

    just_before_reset = datetime(2000, 1, 5, 5, 59, tzinfo=UTC)
    assert (await current_season(session, now=just_before_reset)).id == season1.id

    at_reset = datetime(2000, 1, 5, 6, 0, tzinfo=UTC)
    assert (await current_season(session, now=at_reset)).id == season2.id


async def test_falls_back_to_undated_season_when_nothing_has_started(
    session: AsyncSession,
) -> None:
    expansion = await _make_expansion(session)
    season1 = Season(expansion_id=expansion.id, name="Season 1", slug="season-1")
    season2 = Season(
        expansion_id=expansion.id,
        name="Season 2",
        slug="season-2",
        preseason_start_date=date(2099, 1, 1),
    )
    session.add_all([season1, season2])
    await session.flush()

    # Year 2000, not a recent date: needs `started` to be genuinely empty across the *whole*
    # table (see the comment below), and this repo's shared dev DB always has real Season rows
    # whose own preseason_start_date keeps advancing over time -- a fixed recent "now" will
    # eventually be overtaken by one of those and start failing (as happened here).
    result = await current_season(session, now=datetime(2000, 6, 1, tzinfo=UTC))
    assert result.id == season1.id


# No "returns None when no seasons exist" test: this fixture runs against the real, shared dev
# DB (rolled back per test, but pre-existing committed Season rows are still visible within the
# transaction), which always has at least one real Season row -- that path is exercised by
# current_season's own early-return on an empty select() rather than something coverable here.
#
# current_season() is deliberately not scoped by expansion (see its own docstring), so a "nothing
# has started yet" assertion needs `started` to be genuinely empty across the *whole* table, not
# just the rows this test creates -- any real officer-entered Season row with a past
# preseason_start_date would otherwise always outrank an in-test undated season1. Tests that need
# that empty-`started` state use year-2000 dates (safely before any real season this app will
# ever have); tests that only need a real row to *not yet* be live use a `now` before that real
# row's date instead (see test_falls_back_... below, and shared/season_resolution.py's own
# docstring on why past-expansion seasons are assumed to stay dated further in the past).
