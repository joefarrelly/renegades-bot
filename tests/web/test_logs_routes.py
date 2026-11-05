"""Route-level tests for /logs/ pages.

These run the real FastAPI app against the shared dev Postgres (via the rolled-back `session`
fixture), with only the auth and session dependencies overridden. The point is to exercise the
actual SQLAlchemy load strategy each route uses: `report_boss_summary_data` loads
`Fight.raw_events` with a column deny-list, and a column that `_fight_mechanics_context` reads
but that got left out of that list silently lazy-loads and raises `MissingGreenlet` on the async
session -- a 500 that only shows up when a real report with raw_events goes through the route.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.models import (
    Boss,
    BossPositionWindow,
    Expansion,
    Fight,
    FightAbilityUsage,
    FightPositionCapture,
    FightRawEvents,
    Season,
    Tier,
    TrackedAbility,
    WarcraftLogsReport,
)
from web.deps import get_session, require_officer, require_super_admin
from web.main import app
from web.routers import logs


async def _make_report_with_pull(
    session: AsyncSession, *, boss_name: str = "Ula'tek", with_raw_events: bool = True
) -> WarcraftLogsReport:
    """A report with a single pull. `with_raw_events` controls whether the pull has a
    FightRawEvents row -- the summary route only reaches `_fight_mechanics_context`'s
    column-reading body for pulls that do.
    """
    now = datetime.now(UTC)
    report = WarcraftLogsReport(
        report_code=f"test{int(now.timestamp() * 1000) % 10**12}",
        title="Test Report",
        start_time=now,
        end_time=now,
        imported_at=now,
    )
    session.add(report)
    await session.flush()

    fight = Fight(
        report_id=report.id,
        wcl_fight_id=1,
        boss_name=boss_name,
        difficulty="Heroic",
        pull_number=1,
        kill=False,
        duration_ms=120_000,
        analysis={"deaths": []},
    )
    session.add(fight)
    await session.flush()

    if with_raw_events:
        session.add(
            FightRawEvents(
                fight_id=fight.id,
                deaths=[],
                damage_taken=[],
                casts=[],
                buffs=[],
                healing=[],
                player_details={},
                debuffs=[],
                boss_casts=[],
                interrupts=[],
            )
        )
        await session.flush()

    return report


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


async def test_summary_shell_renders(session: AsyncSession) -> None:
    report = await _make_report_with_pull(session)
    async with _client(session) as client:
        resp = await client.get(f"/logs/{report.id}/summary")
    assert resp.status_code == 200


async def test_summary_data_loads_all_columns_fight_mechanics_reads(
    session: AsyncSession,
) -> None:
    # Regression: `_fight_mechanics_context` reads `raw.boss_casts`/`raw.interrupts`, which were
    # missing from `report_boss_summary_data`'s raw_events load and lazy-loaded into a
    # MissingGreenlet on the async session. A pull with a real FightRawEvents row is required --
    # without one the route returns before touching those columns.
    report = await _make_report_with_pull(session, with_raw_events=True)
    async with _client(session) as client:
        resp = await client.get(f"/logs/{report.id}/summary/data?max_deaths=3")
    assert resp.status_code == 200


async def test_summary_data_handles_pull_without_raw_events(
    session: AsyncSession,
) -> None:
    report = await _make_report_with_pull(session, with_raw_events=False)
    async with _client(session) as client:
        resp = await client.get(f"/logs/{report.id}/summary/data")
    assert resp.status_code == 200


async def test_summary_data_404_for_unknown_report(session: AsyncSession) -> None:
    async with _client(session) as client:
        resp = await client.get("/logs/999999999/summary/data")
    assert resp.status_code == 404


async def test_fight_tab_fragments_render(session: AsyncSession) -> None:
    # The four lazy tab fragments go through the same selectinload(Fight.raw_events) +
    # _fight_view_context load path as fight_detail; a pull with a real FightRawEvents row
    # exercises the mechanics-context body (see the module docstring's MissingGreenlet note).
    report = await _make_report_with_pull(session, with_raw_events=True)
    async with _client(session) as client:
        for tab in ("details", "player", "defensives", "avoidable", "mechanics"):
            resp = await client.get(
                f"/logs/{report.id}/fights/1/tab/{tab}?max_deaths=3"
            )
            assert resp.status_code == 200, tab


async def test_fight_tab_mechanics_renders_entombed_sentinels_sections(
    session: AsyncSession,
) -> None:
    # End-to-end: an Entombed Sentinels pull with real Mark/Toxic Droplets/Unstable Miasma
    # events must render the two new Mechanics-tab sections without a template or context error.
    now = datetime.now(UTC)
    report = WarcraftLogsReport(
        report_code=f"test{int(now.timestamp() * 1000) % 10**12}",
        title="Test Report",
        start_time=now,
        end_time=now,
        imported_at=now,
    )
    session.add(report)
    await session.flush()

    fight = Fight(
        report_id=report.id,
        wcl_fight_id=1,
        boss_name="Entombed Sentinels",
        difficulty="Mythic",
        pull_number=1,
        kill=False,
        duration_ms=120_000,
        analysis={"deaths": []},
    )
    session.add(fight)
    await session.flush()

    players = [{"id": i, "name": f"P{i}", "type": "Priest"} for i in range(1, 5)]
    marks = [
        {
            "timestamp": 5_000,
            "targetID": i,
            "abilityGameID": 1284500,
            "type": "applydebuff",
        }
        for i in (1, 2)
    ] + [
        {
            "timestamp": 5_000,
            "targetID": i,
            "abilityGameID": 1284506,
            "type": "applydebuff",
        }
        for i in (3, 4)
    ]
    session.add(
        FightRawEvents(
            fight_id=fight.id,
            deaths=[],
            damage_taken=[
                {
                    "timestamp": 10_000,
                    "targetID": 1,
                    "abilityGameID": 1284451,
                    "type": "damage",
                },
                {
                    "timestamp": 11_000,
                    "targetID": 2,
                    "abilityGameID": 1284451,
                    "type": "damage",
                },
                {
                    "timestamp": 28_000,
                    "targetID": 3,
                    "abilityGameID": 1288282,
                    "type": "damage",
                },
                {
                    "timestamp": 28_100,
                    "targetID": 4,
                    "abilityGameID": 1288282,
                    "type": "damage",
                },
            ],
            casts=[],
            buffs=[],
            healing=[],
            player_details={"healers": players},
            debuffs=marks
            + [
                {
                    "timestamp": 20_000,
                    "targetID": 3,
                    "abilityGameID": 1288260,
                    "type": "applydebuff",
                },
                # P1 (Left, owes Mark of Acid) stacks Acid past the opener cap (11 > 9), then
                # carries the run past the swap at 60s -- triggers both the overstack and the
                # extension sections. `stack` is WCL's resulting-count field, which the analysis
                # reads directly.
                *(
                    {
                        "timestamp": ts,
                        "targetID": 1,
                        "abilityGameID": 1284500,
                        "type": "applydebuffstack",
                        "stack": stack,
                    }
                    for stack, ts in enumerate(
                        [*range(10_000, 60_000, 5_000), 64_000, 69_000], start=2
                    )
                ),
            ],
            boss_casts=[
                {
                    "timestamp": 60_000,
                    "ability_name": "Vitriolic Stasis",
                    "type": "removebuff",
                }
            ],
            interrupts=[],
        )
    )
    await session.flush()

    async with _client(session) as client:
        resp = await client.get(
            f"/logs/{report.id}/fights/1/tab/mechanics?max_deaths=3"
        )
    assert resp.status_code == 200
    assert "Green circle soaks" in resp.text
    assert "Unstable Miasma soaks" in resp.text
    assert "Mark stack extensions" in resp.text
    assert "Mark overstacks" in resp.text


async def test_summary_data_renders_entombed_sentinels_totals(
    session: AsyncSession,
) -> None:
    # The report summary page rolls the Entombed Sentinels mechanics up into per-player totals
    # grids; an Entombed pull with real Mark/Toxic Droplets/Unstable Miasma events must render
    # those sections without a template or context error.
    now = datetime.now(UTC)
    report = WarcraftLogsReport(
        report_code=f"test{int(now.timestamp() * 1000) % 10**12}",
        title="Test Report",
        start_time=now,
        end_time=now,
        imported_at=now,
    )
    session.add(report)
    await session.flush()

    fight = Fight(
        report_id=report.id,
        wcl_fight_id=1,
        boss_name="Entombed Sentinels",
        difficulty="Mythic",
        pull_number=1,
        kill=False,
        duration_ms=120_000,
        analysis={"deaths": []},
    )
    session.add(fight)
    await session.flush()

    players = [{"id": i, "name": f"P{i}", "type": "Priest"} for i in range(1, 5)]
    marks = [
        {
            "timestamp": 5_000,
            "targetID": i,
            "abilityGameID": 1284500,
            "type": "applydebuff",
        }
        for i in (1, 2)
    ] + [
        {
            "timestamp": 5_000,
            "targetID": i,
            "abilityGameID": 1284506,
            "type": "applydebuff",
        }
        for i in (3, 4)
    ]
    session.add(
        FightRawEvents(
            fight_id=fight.id,
            deaths=[],
            damage_taken=[
                {
                    "timestamp": 10_000,
                    "targetID": 1,
                    "abilityGameID": 1284451,
                    "type": "damage",
                },
                {
                    "timestamp": 28_000,
                    "targetID": 3,
                    "abilityGameID": 1288282,
                    "type": "damage",
                },
            ],
            casts=[],
            buffs=[],
            healing=[],
            player_details={"healers": players},
            debuffs=marks
            + [
                {
                    "timestamp": 20_000,
                    "targetID": 3,
                    "abilityGameID": 1288260,
                    "type": "applydebuff",
                },
                *(
                    {
                        "timestamp": ts,
                        "targetID": 1,
                        "abilityGameID": 1284500,
                        "type": "applydebuffstack",
                    }
                    for ts in (50_000, 55_000, 64_000, 69_000)
                ),
            ],
            boss_casts=[
                {
                    "timestamp": 60_000,
                    "ability_name": "Vitriolic Stasis",
                    "type": "removebuff",
                }
            ],
            interrupts=[],
        )
    )
    await session.flush()

    async with _client(session) as client:
        resp = await client.get(f"/logs/{report.id}/summary/data")
    assert resp.status_code == 200
    assert "Mark violations" in resp.text
    assert "Mark stack extensions" in resp.text
    assert "Mark overstacks" in resp.text
    assert "Unstable Miasma soaks" in resp.text
    assert "Green circle soaks" in resp.text


async def test_fight_page_renders_group_soak_death_note(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A Group Soak death on the Summary tab's "First deaths" list renders co-soakers through
    # _fight_macros.html's group_soak_death_note, which reads class_colors from the macro import's
    # context -- i.e. the route's own dict, not base.html's {% set %}. Both full-page routes must
    # pass it, or this 500s only on pulls where a first-six death was a Group Soak death.
    now = datetime.now(UTC)
    report = WarcraftLogsReport(
        report_code=f"test{int(now.timestamp() * 1000) % 10**12}",
        title="Test Report",
        start_time=now,
        end_time=now,
        imported_at=now,
    )
    session.add(report)
    await session.flush()

    fight = Fight(
        report_id=report.id,
        wcl_fight_id=1,
        boss_name="The Twin Fangs",
        difficulty="Mythic",
        pull_number=1,
        kill=False,
        duration_ms=120_000,
        analysis={
            "deaths": [
                {
                    "player": "P1",
                    "class": "Priest",
                    "timestamp_ms": 12_000,
                    "killing_ability_id": 1290662,
                    "killing_ability_name": "Group Soak",
                }
            ]
        },
    )
    session.add(fight)
    await session.flush()

    players = [{"id": i, "name": f"P{i}", "type": "Priest"} for i in range(1, 4)]
    soak_hits = [
        {"timestamp": ts, "targetID": tid, "abilityGameID": 1290662, "type": "damage"}
        for ts, tid in ((10_000, 1), (12_000, 1), (12_000, 2), (14_000, 3))
    ]
    session.add(
        FightRawEvents(
            fight_id=fight.id,
            deaths=[],
            damage_taken=soak_hits,
            casts=[],
            buffs=[],
            healing=[],
            player_details={"healers": players},
            debuffs=[],
            boss_casts=[],
            interrupts=[],
        )
    )
    await session.flush()

    async def no_phase_transitions(*_args: object) -> None:
        return None

    # fight_detail live-fetches phase transitions from WCL; keep the test off the network.
    monkeypatch.setattr(logs, "_fight_phase_transitions", no_phase_transitions)

    async with _client(session) as client:
        for path in ("fights/1", "latest"):
            resp = await client.get(f"/logs/{report.id}/{path}")
            assert resp.status_code == 200, path
            assert "soaked with" in resp.text, path


async def test_fight_page_renders_coiled_altar_ghost_collision(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A Mythic Coiled Altar ghost collision must render both its Mechanics-tab section and the
    # death note on the Summary tab's "First deaths" list (the tuple-keyed
    # coiled_altar_ghost_collision_deaths lookup in _fight_macros.html) without a template error.
    now = datetime.now(UTC)
    report = WarcraftLogsReport(
        report_code=f"test{int(now.timestamp() * 1000) % 10**12}",
        title="Test Report",
        start_time=now,
        end_time=now,
        imported_at=now,
    )
    session.add(report)
    await session.flush()

    fight = Fight(
        report_id=report.id,
        wcl_fight_id=1,
        boss_name="The Coiled Altar",
        difficulty="Mythic",
        pull_number=1,
        kill=False,
        duration_ms=120_000,
        analysis={
            "deaths": [
                {
                    "player": "P1",
                    "class": "Priest",
                    "timestamp_ms": 11_020,
                    "killing_ability_id": 1312132,
                    "killing_ability_name": "Malevolent Resonance",
                }
            ]
        },
    )
    session.add(fight)
    await session.flush()

    players = [{"id": i, "name": f"P{i}", "type": "Priest"} for i in range(1, 3)]
    debuffs = [
        {
            "timestamp": ts,
            "type": kind,
            "targetID": target,
            "sourceID": 123 if ability == 1285911 else 122,
            "sourceInstance": target,
            "abilityGameID": ability,
        }
        for ts, kind, target, ability in (
            (1_000, "applydebuff", 1, 1285911),
            (1_000, "applydebuff", 2, 1285911),
            (10_000, "applydebuff", 1, 1310744),
            (10_000, "applydebuff", 2, 1310744),
            (11_000, "removedebuff", 1, 1310744),
            (11_000, "removedebuff", 1, 1285911),
            (15_000, "removedebuff", 2, 1310744),
        )
    ]
    session.add(
        FightRawEvents(
            fight_id=fight.id,
            deaths=[],
            damage_taken=[
                {
                    "timestamp": 9_000,
                    "type": "damage",
                    "targetID": target,
                    "resourceActor": 2,
                    "x": 0,
                    "y": 0,
                    "facing": facing,
                }
                for target, facing in ((1, 0), (2, 314))
            ],
            casts=[],
            buffs=[],
            healing=[],
            player_details={"healers": players},
            debuffs=debuffs,
            boss_casts=[],
            interrupts=[],
            # Both ghosts spawned due +x of the origin: P1 faces theirs, P2 faces away.
            coiled_altar_ghost_spawns=[
                {
                    "timestamp": 900,
                    "sourceID": 123,
                    "sourceInstance": i,
                    "x": 1000,
                    "y": 0,
                }
                for i in (1, 2)
            ],
        )
    )
    await session.flush()

    async def no_phase_transitions(*_args: object) -> None:
        return None

    # fight_detail live-fetches phase transitions from WCL; keep the test off the network.
    monkeypatch.setattr(logs, "_fight_phase_transitions", no_phase_transitions)

    async with _client(session) as client:
        page = await client.get(f"/logs/{report.id}/fights/1")
        mechanics = await client.get(f"/logs/{report.id}/fights/1/tab/mechanics")
    assert page.status_code == 200
    assert "ghost collided with" in page.text
    assert mechanics.status_code == 200
    assert "Ghost collisions" in mechanics.text
    assert "survived" in mechanics.text
    assert "looking at their ghost" in mechanics.text


async def test_latest_shows_per_boss_pull_number(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    # /latest must show the same per-boss+difficulty pull number as /fights/{pull_number}, not
    # a bare "Pull": report pull 3 here is the second Ula'tek pull, with another boss in between.
    report = await _make_report_with_pull(session, with_raw_events=False)
    for pull_number, boss_name in ((2, "The Twin Fangs"), (3, "Ula'tek")):
        session.add(
            Fight(
                report_id=report.id,
                wcl_fight_id=pull_number,
                boss_name=boss_name,
                difficulty="Heroic",
                pull_number=pull_number,
                kill=False,
                duration_ms=120_000,
                analysis={"deaths": []},
            )
        )
    await session.flush()

    async def no_phase_transitions(*_args: object) -> None:
        return None

    monkeypatch.setattr(logs, "_fight_phase_transitions", no_phase_transitions)

    async with _client(session) as client:
        for path in ("fights/3", "latest"):
            resp = await client.get(f"/logs/{report.id}/{path}")
            assert resp.status_code == 200, path
            assert "Pull 2 &middot; Heroic" in resp.text, path


async def test_fight_tab_defensives_lists_presses_by_role(
    session: AsyncSession,
) -> None:
    # Uniquely-named TrackedAbility rows, so whatever the dev DB already tracks can't collide.
    uniq = str(abs(hash(object())) % 10**9)
    wall, guard, burst = f"Wall {uniq}", f"Guard {uniq}", f"Burst {uniq}"
    session.add_all(
        [
            TrackedAbility(name=wall, wow_class="Warrior", kind="defensive"),
            TrackedAbility(name=guard, wow_class="Paladin", kind="external"),
            TrackedAbility(name=burst, wow_class="Warrior", kind="dps"),
        ]
    )
    report = await _make_report_with_pull(session, with_raw_events=False)
    fight = await session.scalar(select(Fight).where(Fight.report_id == report.id))
    assert fight is not None
    fight.analysis = {
        "deaths": [
            {
                "player": "Tankguy",
                "class": "Warrior",
                "timestamp_ms": 95_000,
                "killing_ability_name": "Smash",
                "killing_ability_id": 1,
                "killing_ability_icon": None,
            }
        ]
    }

    def cast(source_id: int, name: str, ts: int) -> dict:
        return {
            "sourceID": source_id,
            "ability_name": name,
            "timestamp": ts,
            "type": "cast",
        }

    session.add(
        FightRawEvents(
            fight_id=fight.id,
            deaths=[],
            damage_taken=[],
            casts=[
                cast(1, wall, 65_000),
                cast(1, burst, 10_000),
                cast(2, guard, 30_000),
            ],
            buffs=[],
            healing=[],
            player_details={
                "tanks": [{"id": 1, "name": "Tankguy", "type": "Warrior"}],
                "healers": [{"id": 2, "name": "Healgal", "type": "Paladin"}],
                "dps": [{"id": 3, "name": "Idlemage", "type": "Mage"}],
            },
            debuffs=[],
            boss_casts=[],
            interrupts=[],
        )
    )
    await session.flush()

    async with _client(session) as client:
        resp = await client.get(f"/logs/{report.id}/fights/1/tab/defensives")
    assert resp.status_code == 200
    html = resp.text
    assert html.index("Tanks") < html.index("Healers") < html.index("DPS")
    assert "1:05" in html and wall in html
    assert "Died 1:35" in html
    assert guard in html and "(External)" in html
    assert burst not in html
    assert html.count("No defensives used") == 1


def test_defensive_groups_handles_filler_roster_and_drops_empty_roles() -> None:
    assert logs._defensive_groups([], {}) == []
    groups = logs._defensive_groups(
        {"tanks": [], "dps": [{"id": 7, "name": "Solo", "type": "DeathKnight"}]}, {}
    )
    assert groups == [
        {
            "label": "DPS",
            "players": [
                {
                    "name": "Solo",
                    "class": "Death Knight",
                    "presses": [],
                    "death_ms": None,
                }
            ],
        }
    ]


async def test_fight_tab_unknown_tab_404(session: AsyncSession) -> None:
    report = await _make_report_with_pull(session)
    async with _client(session) as client:
        resp = await client.get(f"/logs/{report.id}/fights/1/tab/bogus")
    assert resp.status_code == 404


async def test_fight_tab_unknown_pull_404(session: AsyncSession) -> None:
    report = await _make_report_with_pull(session)
    async with _client(session) as client:
        resp = await client.get(f"/logs/{report.id}/fights/999/tab/details")
    assert resp.status_code == 404


async def _add_position_capture(session: AsyncSession, fight_id: int) -> None:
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
    window = BossPositionWindow(
        boss_id=boss.id, label="Pull", start_phase_id=1, end_phase_id=1
    )
    session.add(window)
    await session.flush()
    session.add(
        FightPositionCapture(
            fight_id=fight_id,
            window_id=window.id,
            start_ms=0,
            end_ms=1000,
            bounding_box={"minX": 0, "minY": 0, "maxX": 1, "maxY": 1},
            samples=[],
        )
    )
    await session.flush()


async def test_delete_report_removes_pulls_with_positions_and_ability_usage(
    session: AsyncSession,
) -> None:
    # Regression: a pull with a cached position capture (or ability-usage row) made the report
    # delete 500 on the fight_position_captures -> fights FK, since only FightRawEvents was
    # cleared before the Fight rows.
    report = await _make_report_with_pull(session, with_raw_events=True)
    fight_id = await session.scalar(
        select(Fight.id).where(Fight.report_id == report.id)
    )
    await _add_position_capture(session, fight_id)
    session.add(FightAbilityUsage(fight_id=fight_id, usage=[]))
    await session.flush()

    async with _client(session) as client:
        resp = await client.post(f"/logs/{report.id}/delete")
    assert resp.status_code == 303

    for model in (Fight, FightRawEvents, FightAbilityUsage, FightPositionCapture):
        column = model.id if model is Fight else model.fight_id
        count = await session.scalar(
            select(func.count()).select_from(model).where(column == fight_id)
        )
        assert count == 0, model.__name__
    await session.refresh(report)
    assert report.ignored is True


def _occurrence(number: int, break_times: list[int], tethered: list[str]) -> dict:
    return {
        "occurrence": number,
        "sides": [{"players": [{"player": name} for name in tethered]}],
        "batches": [{"snaps": [{"timestamp_ms": ts} for ts in break_times]}],
    }


def test_tether_defensive_windows_keeps_presses_ten_seconds_either_side() -> None:
    def press(ts: int) -> dict:
        return {"timestamp_ms": ts, "kind": "defensive", "name": f"at {ts}"}

    groups = [
        {
            "label": "DPS",
            "players": [
                {
                    "name": "Snapper",
                    "presses": [press(t) for t in (89_999, 90_000, 125_000, 125_001)],
                },
                {"name": "Bystander", "presses": [press(5_000)]},
            ],
        }
    ]
    windows = logs._tether_defensive_windows(
        [
            _occurrence(1, [115_000, 100_000], ["Snapper"]),
            _occurrence(2, [], ["Bystander"]),
        ],
        groups,
    )

    assert len(windows) == 1
    window = windows[0]
    assert (window["start_ms"], window["end_ms"]) == (90_000, 125_000)
    assert (window["first_break_ms"], window["last_break_ms"]) == (100_000, 115_000)
    snapper, bystander = window["groups"][0]["players"]
    assert [p["timestamp_ms"] for p in snapper["presses"]] == [90_000, 125_000]
    assert snapper["tethered"] and not bystander["tethered"]
    assert bystander["presses"] == []
    assert len(groups[0]["players"][0]["presses"]) == 4


def test_tether_defensive_windows_clamps_start_to_pull_start() -> None:
    windows = logs._tether_defensive_windows([_occurrence(1, [3_000], [])], [])
    assert windows[0]["start_ms"] == 0
