"""One test per private asyncio hook used in faultbed/runtime/_compat.py.

These fail first if a new Python version changes asyncio internals.
"""

from __future__ import annotations

import asyncio
import contextvars

from faultbed.runtime import _compat
from faultbed.runtime.loop import SimEventLoop


def test_run_handle_runs_the_callback_in_its_context() -> None:
    var: contextvars.ContextVar[int] = contextvars.ContextVar("var", default=0)
    ctx = contextvars.copy_context()
    ctx.run(var.set, 7)
    seen: list[int] = []
    loop = SimEventLoop()
    try:
        handle = asyncio.Handle(lambda: seen.append(var.get()), (), loop, ctx)
        _compat.run_handle(handle)
    finally:
        loop.close()
    assert seen == [7]


def test_run_handle_routes_exceptions_to_the_loop() -> None:
    contexts: list[dict[str, object]] = []
    loop = SimEventLoop()
    loop.set_exception_handler(lambda _l, c: contexts.append(c))
    try:
        _compat.run_handle(asyncio.Handle(lambda: 1 / 0, (), loop, None))
    finally:
        loop.close()
    assert isinstance(contexts[0]["exception"], ZeroDivisionError)


def test_set_running_loop_is_seen_by_get_running_loop() -> None:
    loop = SimEventLoop()
    try:
        assert _compat.get_running_loop_or_none() is None
        _compat.set_running_loop(loop)
        try:
            assert asyncio.get_running_loop() is loop
        finally:
            _compat.set_running_loop(None)
        assert _compat.get_running_loop_or_none() is None
    finally:
        loop.close()


def test_timer_handle_cancel_calls_the_loop_hook() -> None:
    calls: list[asyncio.TimerHandle] = []

    class Spy(SimEventLoop):
        def _timer_handle_cancelled(self, handle: asyncio.TimerHandle) -> None:
            calls.append(handle)

    assert hasattr(SimEventLoop, _compat.TIMER_CANCELLED_HOOK)
    loop = Spy()
    try:
        handle = loop.call_later(5, lambda: None)
        handle.cancel()
        handle.cancel()  # second cancel must not call the hook again
    finally:
        loop.close()
    assert calls == [handle]
