"""Route-level tests for /settings/ position-window ordering.

Real FastAPI app against the shared dev Postgres (rolled-back `session` fixture), auth deps
overridden. Covers the drag-to-reorder endpoint plus the append-on-create behaviour that keeps a
new window last in `Boss.position_windows`.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from shared.models import (
    Boss,
    BossPositionWindow,
    Expansion,
    Season,
    Tier,
)
from web.deps import get_session, require_officer, require_super_admin
from web.main import app


async def _make_boss(session: AsyncSession) -> Boss:
    uniq = str(abs(hash(object())) % 10**9)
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


def _window(boss_id: int, label: str, sort_order: int) -> BossPositionWindow:
    return BossPositionWindow(
        boss_id=boss_id,
        label=label,
        sort_order=sort_order,
        start_phase_id=1,
        start_offset_ms=0,
        end_phase_id=2,
        end_offset_ms=0,
    )


@asynccontextmanager
async def _client(session: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    fake_user = {
        "email": "officer@example.com",
        "name": "Officer",
        "is_super_admin": True,
    }
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[require_officer] = lambda: fake_user
    app.dependency_overrides[require_super_admin] = lambda: fake_user
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


async def _labels_in_order(session: AsyncSession, boss_id: int) -> list[str]:
    boss = await session.scalar(
        select(Boss)
        .where(Boss.id == boss_id)
        .options(selectinload(Boss.position_windows))
    )
    return [w.label for w in boss.position_windows]


async def test_reorder_rewrites_sort_order_and_relationship_order(
    session: AsyncSession,
) -> None:
    boss = await _make_boss(session)
    windows = [
        _window(boss.id, "A", 0),
        _window(boss.id, "B", 1),
        _window(boss.id, "C", 2),
    ]
    session.add_all(windows)
    await session.flush()
    ids_by_label = {w.label: w.id for w in windows}

    async with _client(session) as client:
        resp = await client.post(
            "/settings/position-windows/reorder",
            json={
                "window_ids": [
                    ids_by_label["C"],
                    ids_by_label["A"],
                    ids_by_label["B"],
                ]
            },
        )
    assert resp.status_code == 200
    assert await _labels_in_order(session, boss.id) == ["C", "A", "B"]


async def test_reorder_ignores_unknown_window_ids(session: AsyncSession) -> None:
    boss = await _make_boss(session)
    windows = [_window(boss.id, "A", 0), _window(boss.id, "B", 1)]
    session.add_all(windows)
    await session.flush()
    ids_by_label = {w.label: w.id for w in windows}

    async with _client(session) as client:
        resp = await client.post(
            "/settings/position-windows/reorder",
            json={"window_ids": [999999999, ids_by_label["B"], ids_by_label["A"]]},
        )
    assert resp.status_code == 200
    # The two real windows still take the ordering from their slots in the list (1 and 2).
    assert await _labels_in_order(session, boss.id) == ["B", "A"]


async def test_create_position_window_appends_last(session: AsyncSession) -> None:
    boss = await _make_boss(session)
    session.add_all([_window(boss.id, "First", 0), _window(boss.id, "Second", 1)])
    await session.flush()

    async with _client(session) as client:
        resp = await client.post(
            f"/settings/bosses/{boss.id}/position-windows",
            data={
                "label": "Third",
                "start_phase_id": "1",
                "end_phase_id": "2",
            },
            follow_redirects=False,
        )
    assert resp.status_code == 303
    new_window = await session.scalar(
        select(BossPositionWindow).where(
            BossPositionWindow.boss_id == boss.id, BossPositionWindow.label == "Third"
        )
    )
    assert new_window.sort_order == 2
    assert await _labels_in_order(session, boss.id) == ["First", "Second", "Third"]
