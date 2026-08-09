from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.models import Season, Tier
from shared.season_resolution import current_season


async def resolve_season(
    session: AsyncSession, requested: str | None
) -> tuple[list[str], str | None]:
    """Resolves which season a page should scope to, defaulting to whichever season is "current"
    per shared/season_resolution.py:current_season (Season.preseason_start_date-driven, not
    a plain string sort) when `requested` is unset or no longer exists. Shared by every
    season-aware page (Kills, Boss Loot, Logs Bosses, Surveys, BoEs) so "default to the current
    season" logic lives in one place instead of being reimplemented per router. Returns
    `(all_seasons, season)`: `season` is the season's *name* (every season-aware page's
    `?season=` query param and dropdown stay name-based for readable URLs, even though `Tier`
    itself now links to `Season` by id) and is `None` only when no `Tier` rows exist at all yet,
    in which case callers should skip filtering rather than filter to nothing.
    """
    all_seasons = list(
        await session.scalars(
            select(Season.name)
            .join(Tier, Tier.season_id == Season.id)
            .distinct()
            .order_by(Season.name)
        )
    )
    if not all_seasons:
        return [], None
    if requested is None or requested not in all_seasons:
        season = await current_season(session)
        requested = season.name if season else all_seasons[-1]
    return all_seasons, requested
