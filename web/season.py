from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.models import Tier


async def resolve_season(
    session: AsyncSession, requested: str | None
) -> tuple[list[str], str | None]:
    """Resolves which season a page should scope to, defaulting to the newest `Tier.season`
    (plain string sort, e.g. "Season 2" > "Season 1") when `requested` is unset or no longer
    exists. Shared by every season-aware page (Kills, Boss Loot, Logs Bosses, Surveys, BoEs) so
    "default to the newest season" logic lives in one place instead of being reimplemented per
    router. Returns `(all_seasons, season)` -- `season` is `None` only when no `Tier` rows exist
    at all yet, in which case callers should skip filtering rather than filter to nothing.
    """
    all_seasons = list(
        await session.scalars(select(Tier.season).distinct().order_by(Tier.season))
    )
    if not all_seasons:
        return [], None
    if requested is None or requested not in all_seasons:
        requested = all_seasons[-1]
    return all_seasons, requested
