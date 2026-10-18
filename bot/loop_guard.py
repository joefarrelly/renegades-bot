"""Guard for discord.ext.tasks loop bodies.

An exception escaping a `tasks.loop` body stops that loop permanently and silently: no later
iteration runs until the bot restarts. Confirmed live when one dropped Blizzard connection
mid-vault-sync ended every later 2-hourly checks sync for two days. Every scheduled loop's body
goes through `keep_loop_alive` so one failed run is logged and the next iteration still happens.
"""

import functools
import logging
from collections.abc import Awaitable, Callable


def keep_loop_alive[**P](
    description: str,
) -> Callable[[Callable[P, Awaitable[None]]], Callable[P, Awaitable[None]]]:
    """Decorates a loop body so any Exception is logged (to the body's own module logger, with
    traceback) instead of propagating into discord.ext.tasks. Apply it beneath `@tasks.loop`.
    asyncio.CancelledError is a BaseException, so `loop.cancel()` still works.

    Args:
        description: What the loop does, used as "<description> failed" in the log line.
    """

    def decorate(func: Callable[P, Awaitable[None]]) -> Callable[P, Awaitable[None]]:
        log = logging.getLogger(func.__module__)

        @functools.wraps(func)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> None:
            try:
                await func(*args, **kwargs)
            except Exception:
                log.exception("%s failed", description)

        return wrapper

    return decorate
