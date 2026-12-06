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
    # A traceback raised inside the callback keeps this frame alive (Python 3.11+ links
    # f_back on exit). Drop the handle so it cannot form task -> exception -> frame ->
    # handle -> task cycles, exactly as Handle._run does with ``self = None``.
    del handle


def set_running_loop(loop: asyncio.AbstractEventLoop | None) -> None:
    """Make ``asyncio.get_running_loop()`` return ``loop`` in this thread."""
    asyncio.events._set_running_loop(loop)


def get_running_loop_or_none() -> asyncio.AbstractEventLoop | None:
    return asyncio.events._get_running_loop()


# ``random.SystemRandom`` (and so ``secrets``) reads entropy through ``random._urandom``,
# a reference to os.urandom captured when the random module was imported.
RANDOM_URANDOM_ATTR = "_urandom"


def silence_destroy_pending(task: asyncio.Task[object]) -> None:
    """Stop asyncio logging "Task was destroyed but it is pending!" for this task.

    Used for tasks of a process killed with ``kill -9`` semantics: they are abandoned on
    purpose and never resume.
    """
    task._log_destroy_pending = False  # type: ignore[attr-defined]


def anyio_worker_thread_hook() -> tuple[type[object], str] | None:
    """Where anyio's asyncio backend starts worker threads (``to_thread.run_sync``).

    Patching the backend method, not ``anyio.to_thread.run_sync``, also covers code that
    imported ``run_sync`` by name. Returns None if anyio is not installed.
    """
    try:
        from anyio._backends._asyncio import AsyncIOBackend
    except ImportError:
        return None
    return AsyncIOBackend, "run_sync_in_worker_thread"


# ``asyncio.TimerHandle.cancel()`` calls ``loop._timer_handle_cancelled(handle)`` on the
# owning loop. SimEventLoop defines that method; its name is fixed by asyncio.
TIMER_CANCELLED_HOOK = "_timer_handle_cancelled"
