"""The only place faultbed touches private asyncio APIs.

Each function here is covered by ``tests/runtime/test_compat.py`` on every supported
Python version (see ADR-0001, Consequences).
"""

from __future__ import annotations

import asyncio
import asyncio.events


def run_handle(handle: asyncio.Handle) -> None:
    """Run a ready callback in its context, routing exceptions to the loop's handler.

    ``Handle._run`` is what ``BaseEventLoop`` calls. It runs the callback inside the
    handle's ``contextvars.Context`` and calls ``loop.call_exception_handler`` on error.
    """
    handle._run()


def set_running_loop(loop: asyncio.AbstractEventLoop | None) -> None:
    """Make ``asyncio.get_running_loop()`` return ``loop`` in this thread."""
    asyncio.events._set_running_loop(loop)


def get_running_loop_or_none() -> asyncio.AbstractEventLoop | None:
    return asyncio.events._get_running_loop()


# ``asyncio.TimerHandle.cancel()`` calls ``loop._timer_handle_cancelled(handle)`` on the
# owning loop. SimEventLoop defines that method; its name is fixed by asyncio.
TIMER_CANCELLED_HOOK = "_timer_handle_cancelled"
