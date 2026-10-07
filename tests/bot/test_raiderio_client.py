import logging

import httpx
import pytest

from bot.raiderio_client import WeeklyMplusRuns, fetch_character_mplus_weekly_runs


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _api_run(dungeon: str, level: int, completed_at: str) -> dict:
    return {"dungeon": dungeon, "mythic_level": level, "completed_at": completed_at}


async def test_returns_this_and_previous_week_runs_from_one_request() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "mythic_plus_weekly_highest_level_runs": [
                    _api_run("Murder Row", 12, "2026-10-07T20:00:00.000Z")
                ],
                "mythic_plus_previous_weekly_highest_level_runs": [
                    _api_run("Voidscar Arena", 10, "2026-09-28T21:08:34.000Z")
                ],
            },
        )

    async with _client(handler) as client:
        runs = await fetch_character_mplus_weekly_runs(
            client, "shattered-hand", "Wowser"
        )

    assert len(requests) == 1
    assert runs == WeeklyMplusRuns(
        this_week=[
            {
                "dungeon_name": "Murder Row",
                "keystone_level": 12,
                "completed_timestamp": 1791403200000,
            }
        ],
        previous_week=[
            {
                "dungeon_name": "Voidscar Arena",
                "keystone_level": 10,
                "completed_timestamp": 1790629714000,
            }
        ],
    )


async def test_unknown_character_returns_empty_without_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with _client(lambda request: httpx.Response(404)) as client:
        runs = await fetch_character_mplus_weekly_runs(
            client, "shattered-hand", "Nobody"
        )

    assert runs == WeeklyMplusRuns([], [])
    assert not caplog.records


async def test_failed_request_logs_warning_and_returns_empty(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="bot.raiderio_client")

    async with _client(lambda request: httpx.Response(503)) as client:
        runs = await fetch_character_mplus_weekly_runs(
            client, "shattered-hand", "Wowser"
        )

    assert runs == WeeklyMplusRuns([], [])
    assert "raider.io M+ fetch failed for Wowser-shattered-hand" in caplog.text


async def test_malformed_response_logs_warning_and_returns_empty(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="bot.raiderio_client")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"mythic_plus_weekly_highest_level_runs": [{"dungeon": "Murder Row"}]},
        )

    async with _client(handler) as client:
        runs = await fetch_character_mplus_weekly_runs(
            client, "shattered-hand", "Wowser"
        )

    assert runs == WeeklyMplusRuns([], [])
    assert "raider.io M+ fetch failed" in caplog.text
