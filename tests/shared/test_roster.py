from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.models import Raider
from shared.roster import SYNC_GRACE, history_sync_scope

NOW = datetime(2026, 10, 22, 12, 0, tzinfo=timezone.utc)


async def _raider(
    session: AsyncSession, is_active: bool, deactivated_at: datetime | None
) -> Raider:
    raider = Raider(
        character_name=f"Scope{uuid4().hex[:8]}",
        realm_slug="draenor",
        wow_class="Priest",
        is_active=is_active,
        deactivated_at=deactivated_at,
    )
    session.add(raider)
    await session.flush()
    return raider


async def test_scope_covers_active_and_recently_deactivated_only(
    session: AsyncSession,
) -> None:
    active = await _raider(session, True, None)
    recent = await _raider(session, False, NOW - timedelta(days=3))
    edge = await _raider(session, False, NOW - SYNC_GRACE)
    expired = await _raider(session, False, NOW - SYNC_GRACE - timedelta(minutes=1))
    legacy = await _raider(session, False, None)
    ids = [r.id for r in (active, recent, edge, expired, legacy)]

    in_scope = set(
        await session.scalars(
            select(Raider.id).where(history_sync_scope(NOW), Raider.id.in_(ids))
        )
    )

    assert in_scope == {active.id, recent.id, edge.id}
