from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from shared.models import Season, Tier
from shared.season_resolution import current_season


async def resolve_season(
    session: AsyncSession,
    requested_expansion_slug: str | None,
    requested_season_slug: str | None,
) -> tuple[list[Season], Season | None]:
    """Resolves which season a page should scope to, defaulting to whichever season is "current"
    per shared/season_resolution.py:current_season (Season.preseason_start_date-driven, not
    a plain string sort) when `requested_expansion_slug`/`requested_season_slug` are unset or
    don't match a real season. Shared by every season-aware page (Kills, Boss Loot, Logs Bosses,
    Surveys, BoEs) so "default to the current season" logic lives in one place instead of being
    reimplemented per router.

    Returns `(all_seasons, season)`: `all_seasons` is every `Season` row with at least one `Tier`
    (with `.expansion` eager-loaded, so a page can build an `?expansion=<slug>&season=<slug>`
    link for each without a further query), ordered by name. `season` is the resolved `Season`
    row itself, not a name -- every season-aware page filters by `season_id` directly rather than
    string-matching `Season.name`, which was ambiguous once two expansions could share a season
    name (see `Season`'s own docstring). `season` is `None` only when no `Tier` rows exist at all
    yet, in which case callers should skip filtering rather than filter to nothing.
    """
    all_seasons = list(
        await session.scalars(
            select(Season)
            .join(Tier, Tier.season_id == Season.id)
            .distinct()
            .order_by(Season.name)
            .options(selectinload(Season.expansion))
        )
    )
    if not all_seasons:
        return [], None

    season = None
    if requested_expansion_slug is not None and requested_season_slug is not None:
        season = next(
            (
                s
                for s in all_seasons
                if s.expansion.slug == requested_expansion_slug
                and s.slug == requested_season_slug
            ),
            None,
        )
    if season is None:
        season = await current_season(session) or all_seasons[-1]
    return all_seasons, season
