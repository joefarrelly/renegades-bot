"""Route-level tests for the public /vault/ accountability board, against the rolled-back dev
Postgres session with only the session dependency overridden: no auth override, since the page
must work logged out.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import uuid4

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from shared.models import Raider, WeeklyVault
from shared.vault import current_week_start
from web.deps import get_session
from web.main import app


@asynccontextmanager
async def _client(session: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    app.dependency_overrides[get_session] = lambda: session
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


async def _raider_with_runs(session: AsyncSession) -> Raider:
    raider = Raider(
        character_name=f"PublicVault{uuid4().hex[:8]}",
        realm_slug="shattered-hand",
        wow_class="Priest",
    )
    session.add(raider)
    await session.flush()
    session.add(
        WeeklyVault(
            raider_id=raider.id,
            week_start=current_week_start(),
            mplus_runs=[{"dungeon_name": "Test Dungeon", "keystone_level": 12}],
            synced_at=datetime.now(tz=UTC),
        )
    )
    await session.flush()
    return raider


async def test_vault_renders_two_weeks_logged_out(
    session: AsyncSession,
) -> None:
    raider = await _raider_with_runs(session)
    async with _client(session) as client:
        resp = await client.get("/vault/")
    assert resp.status_code == 200
    assert raider.character_name in resp.text
    assert "+12" in resp.text
    assert "This week" in resp.text
    assert "Last week" in resp.text
    assert "2 weeks ago" not in resp.text


async def test_vault_has_no_officer_nav(session: AsyncSession) -> None:
    await _raider_with_runs(session)
    async with _client(session) as client:
        resp = await client.get("/vault/")
    assert "<title>Renegades</title>" in resp.text
    assert 'href="/settings/"' not in resp.text


async def test_vault_has_discord_preview_tags(session: AsyncSession) -> None:
    await _raider_with_runs(session)
    async with _client(session) as client:
        resp = await client.get("/vault/")
    assert '<meta property="og:title" content="Renegades: week of' in resp.text
    assert "all clear. Vault resets in" in resp.text


async def test_checks_still_requires_login(session: AsyncSession) -> None:
    async with _client(session) as client:
        resp = await client.get("/checks/")
    assert resp.status_code in (302, 307)
