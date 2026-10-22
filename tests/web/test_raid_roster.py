from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from shared.models import Raider
from web.routers import raid as raid_module
from web.routers.raid import _sync_roster


def _character(name: str) -> dict:
    return {
        "id": 1,
        "name": name,
        "realm": "Draenor",
        "class": "Priest",
        "rank": "Main",
    }


async def test_roster_sync_stamps_and_clears_deactivated_at(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    leaving = Raider(
        character_name=f"Leaving{uuid4().hex[:8]}",
        realm_slug="draenor",
        wow_class="Priest",
        is_active=True,
        discord_id="123",
    )
    returning = Raider(
        character_name=f"Returning{uuid4().hex[:8]}",
        realm_slug="draenor",
        wow_class="Priest",
        is_active=False,
        deactivated_at=datetime(2026, 10, 16, tzinfo=timezone.utc),
    )
    session.add_all([leaving, returning])
    await session.flush()

    async def _fetch(client) -> list[dict]:
        return [_character(returning.character_name)]

    monkeypatch.setattr(raid_module, "fetch_characters", _fetch)
    await _sync_roster(session, client=None)

    assert leaving.is_active is False
    assert leaving.deactivated_at is not None
    assert leaving.discord_id is None
    assert returning.is_active is True
    assert returning.deactivated_at is None
