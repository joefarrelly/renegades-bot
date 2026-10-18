import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.cogs import sync_kills as sync_kills_module
from bot.cogs.sync_kills import SyncKills, sync_kills
from shared.models import Boss, Expansion, Raider, RaiderKill, Season, Tier


async def _make_boss(session: AsyncSession) -> Boss:
    uniq = uuid4().hex[:8]
    expansion = Expansion(name=f"Exp {uniq}", slug=f"exp-{uniq}")
    session.add(expansion)
    await session.flush()
    season = Season(expansion_id=expansion.id, name="Season 1", slug=f"s1-{uniq}")
    session.add(season)
    await session.flush()
    tier = Tier(
        expansion_id=expansion.id,
        name=f"Raid {uniq}",
        slug=f"raid-{uniq}",
        season_id=season.id,
        order=0,
    )
    session.add(tier)
    await session.flush()
    boss = Boss(tier_id=tier.id, name=f"Boss {uniq}", order=1)
    session.add(boss)
    await session.flush()
    return boss


async def _linked_raider(session: AsyncSession) -> Raider:
    raider = Raider(
        character_name=f"KillTest{uuid4().hex[:8]}",
        realm_slug="shattered-hand",
        wow_class="Priest",
        discord_id=str(uuid4().int)[:18],
        is_active=True,
    )
    session.add(raider)
    await session.flush()
    return raider


async def test_sync_kills_skips_raider_on_dropped_connection(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    boss = await _make_boss(session)
    failing = await _linked_raider(session)
    healthy = await _linked_raider(session)

    @asynccontextmanager
    async def _factory() -> AsyncIterator[AsyncSession]:
        yield session

    async def _token() -> str:
        return "token"

    async def _kills(client, token, realm, name) -> set[str]:
        if name == failing.character_name:
            raise httpx.RemoteProtocolError("peer closed connection")
        return {boss.name.lower()}

    monkeypatch.setattr(sync_kills_module, "AsyncSessionLocal", _factory)
    monkeypatch.setattr(sync_kills_module, "get_token", _token)
    monkeypatch.setattr(sync_kills_module, "_fetch_mythic_kills", _kills)

    await sync_kills()

    killers = set(
        await session.scalars(
            select(RaiderKill.raider_id).where(RaiderKill.boss_id == boss.id)
        )
    )
    assert healthy.id in killers
    assert failing.id not in killers


async def test_nightly_sync_loop_survives_a_failed_run(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def _boom(include_talents: bool = False) -> None:
        raise httpx.RemoteProtocolError("peer closed connection")

    monkeypatch.setattr(sync_kills_module, "run_nightly_sync", _boom)

    with caplog.at_level(logging.ERROR, logger=sync_kills_module.log.name):
        await SyncKills.sync_loop.coro(None)

    assert "Nightly sync failed" in caplog.text
