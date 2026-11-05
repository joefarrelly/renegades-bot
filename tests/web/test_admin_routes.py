"""Route-level tests for /admin/'s fight-reanalyze controls, against the rolled-back dev Postgres
session with only auth/session dependencies overridden. The spawned subprocess itself is
stubbed out: these check which scope the button asks for, not the reanalysis.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from shared.models import Fight, WarcraftLogsReport
from web.deps import get_session, require_real_super_admin
from web.main import app
from web.routers import admin


@asynccontextmanager
async def _client(session: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    fake_user = {"email": "admin@example.com", "name": "Admin", "is_super_admin": True}
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[require_real_super_admin] = lambda: fake_user
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Records each spawn_reanalyze_subprocess call's kwargs instead of running it."""
    calls: list[dict[str, Any]] = []

    async def _record(**kwargs: Any) -> None:
        calls.append(kwargs)

    monkeypatch.setattr(admin, "spawn_reanalyze_subprocess", _record)
    return calls


async def _report(
    session: AsyncSession, title: str, *, with_pull: bool
) -> WarcraftLogsReport:
    now = datetime.now(UTC)
    report = WarcraftLogsReport(
        report_code=f"ad{uuid4().hex[:12]}",
        title=title,
        start_time=now,
        end_time=now,
        imported_at=now,
    )
    session.add(report)
    await session.flush()
    if with_pull:
        session.add(
            Fight(
                report_id=report.id,
                wcl_fight_id=1,
                boss_name="Boss",
                difficulty="Heroic",
                pull_number=1,
                kill=False,
                duration_ms=1,
                analysis={},
            )
        )
        await session.flush()
    return report


async def test_admin_index_lists_reports_with_pulls_for_reanalyze(
    session: AsyncSession,
) -> None:
    uniq = uuid4().hex[:9]
    with_pull = await _report(session, f"Raid night {uniq}", with_pull=True)
    await _report(session, f"Empty report {uniq}", with_pull=False)

    async with _client(session) as client:
        resp = await client.get("/admin/")

    assert resp.status_code == 200
    assert f'<option value="{with_pull.id}">' in resp.text
    assert f"Empty report {uniq}" not in resp.text


async def test_reanalyze_blank_report_runs_all(
    session: AsyncSession, spawned: list[dict[str, Any]]
) -> None:
    async with _client(session) as client:
        resp = await client.post("/admin/sync/reanalyze", data={"report_id": ""})

    assert resp.status_code == 303
    assert spawned == [{}]


async def test_reanalyze_one_report(
    session: AsyncSession, spawned: list[dict[str, Any]]
) -> None:
    report = await _report(session, "One night", with_pull=True)

    async with _client(session) as client:
        resp = await client.post(
            "/admin/sync/reanalyze", data={"report_id": str(report.id)}
        )

    assert resp.status_code == 303
    assert (
        "One+night" in resp.headers["location"]
        or "One%20night" in resp.headers["location"]
    )
    assert spawned == [{"report_id": report.id}]


@pytest.mark.parametrize("report_id", ["-1", "abc"])
async def test_reanalyze_unknown_report_404s(
    session: AsyncSession, spawned: list[dict[str, Any]], report_id: str
) -> None:
    async with _client(session) as client:
        resp = await client.post("/admin/sync/reanalyze", data={"report_id": report_id})

    assert resp.status_code == 404
    assert spawned == []
