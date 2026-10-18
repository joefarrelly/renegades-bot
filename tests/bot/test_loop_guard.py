import asyncio
import importlib
import logging
import pkgutil

import pytest
from discord.ext import tasks

import bot.cogs
from bot.loop_guard import keep_loop_alive

# Has its own inline guard, since a failed poll also has to reset its adaptive poll state.
_SELF_GUARDED_LOOPS = {"bot.cogs.logs.Logs._poll"}


async def test_keep_loop_alive_logs_and_swallows_exception(
    caplog: pytest.LogCaptureFixture,
) -> None:
    @keep_loop_alive("Test loop")
    async def _boom() -> None:
        raise RuntimeError("kaboom")

    with caplog.at_level(logging.ERROR, logger=__name__):
        await _boom()

    assert "Test loop failed" in caplog.text
    assert "kaboom" in caplog.text


async def test_keep_loop_alive_lets_cancellation_through() -> None:
    @keep_loop_alive("Test loop")
    async def _cancelled() -> None:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await _cancelled()


async def test_keep_loop_alive_runs_body_normally() -> None:
    calls: list[int] = []

    @keep_loop_alive("Test loop")
    async def _body(value: int) -> None:
        calls.append(value)

    await _body(7)

    assert calls == [7]


def test_every_cog_task_loop_is_guarded() -> None:
    async def _noop() -> None:
        return None

    guard_code = keep_loop_alive("probe")(_noop).__code__
    unguarded = []
    for module_info in pkgutil.iter_modules(bot.cogs.__path__):
        module = importlib.import_module(f"bot.cogs.{module_info.name}")
        for cls in vars(module).values():
            if not isinstance(cls, type) or cls.__module__ != module.__name__:
                continue
            for attr_name, attr in vars(cls).items():
                if not isinstance(attr, tasks.Loop):
                    continue
                qualified = f"{module.__name__}.{cls.__name__}.{attr_name}"
                if qualified in _SELF_GUARDED_LOOPS:
                    continue
                if attr.coro.__code__ is not guard_code:
                    unguarded.append(qualified)

    assert (
        unguarded == []
    ), f"Decorate these loop bodies with @keep_loop_alive: {unguarded}"
