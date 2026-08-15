"""Determines the app's single, shared notion of "current season" (see shared/models.py:Season),
used both for page-default season selection (web/season.py:resolve_season) and the automatic
stamps that tag new data with a season on write (RaiderGearSnapshot.season_id,
WeeklyVault.season_id, SeasonSurvey.season_id, BoeItem.season_id).
"""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from shared.models import Season
from shared.vault import current_week_start


async def current_season(
    session: AsyncSession, now: datetime | None = None
) -> Season | None:
    """The Season row whose preseason_start_date has most recently passed as of `now`
    (defaults to the real current time) -- i.e. whichever season is "live" right now.

    Compared against `shared.vault.current_week_start(now)` (the most recent Wednesday Great
    Vault reset, Europe/London-local so it's already DST-aware -- 5am UTC in BST, 6am UTC in
    GMT) rather than a bare calendar date, so season switchover lands on the same weekly-reset
    boundary the vault/gear-snapshot weeks already use, not an arbitrary UTC midnight sitting
    hours before that week's real reset.

    A Season with no preseason_start_date set (the implicit baseline -- see Season's docstring)
    is only picked once no dated season's start has passed yet; among several undated seasons
    (shouldn't normally happen) the most recently created one wins. If every Season row is dated
    but all of them are still in the future (e.g. next season configured ahead of time with
    nothing live yet), falls back to whichever's start is soonest rather than returning None.
    Returns None only if no Season rows exist at all.

    Ties on preseason_start_date (e.g. two seasons both launching on the same reset day) are
    broken by highest id, i.e. whichever was created most recently -- same tie-break already used
    for the undated case below, and needed for determinism: `max()` would otherwise silently keep
    whichever row the DB happened to return first.

    Deliberately not scoped by expansion, even though Season.name only guarantees uniqueness per
    expansion (a season number recurs each expansion): comparing every Season row's dates
    globally still converges on the right one without needing to know which expansion is
    "active" (a concept this app has no separate flag for), since a past expansion's seasons are
    all dated further in the past than the current one's.
    """
    effective_date = current_week_start(now)
    seasons = list(
        await session.scalars(select(Season).options(selectinload(Season.expansion)))
    )
    if not seasons:
        return None

    started = [
        s
        for s in seasons
        if s.preseason_start_date and s.preseason_start_date <= effective_date
    ]
    if started:
        return max(started, key=lambda s: (s.preseason_start_date, s.id))

    undated = [s for s in seasons if s.preseason_start_date is None]
    if undated:
        return max(undated, key=lambda s: s.id)

    return min(seasons, key=lambda s: s.preseason_start_date)
