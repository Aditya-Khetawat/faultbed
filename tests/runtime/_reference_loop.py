"""asyncio's own event loop on a virtual clock: the reference for differential tests.

``ReferenceLoop`` is the stock ``asyncio.SelectorEventLoop`` (so every scheduling rule is
asyncio's own code) with a fake selector: ``select(timeout)`` advances a virtual clock by
``timeout`` instead of blocking. Two test-only adjustments make it comparable with
SimEventLoop:

* ``select`` jumps the clock exactly to the next deadline, and the clock resolution is one
  ulp, so a timer is due exactly when ``when <= now`` (timers are never merged);
* timers with equal deadlines pop in insertion order (asyncio's heap compares ``when``
  only, which leaves ties to heap layout; real timers almost never tie exactly).

Test code only: it uses private asyncio attributes freely.
"""

from __future__ import annotations

import asyncio
import heapq
import itertools
import math
import selectors
import weakref
from collections.abc import Awaitable, Callable
from typing import Any


class ReferenceDeadlock(RuntimeError):
    pass


class _Clock:
    now = 0.0
    loop: asyncio.BaseEventLoop | None = None


class _FakeSelector(selectors.BaseSelector):
    def __init__(self, clock: _Clock) -> None:
        self._clock = clock
        self._map: dict[int, selectors.SelectorKey] = {}

    @staticmethod
    def _fd(fileobj: Any) -> int:
        return fileobj if isinstance(fileobj, int) else fileobj.fileno()

    def register(self, fileobj: Any, events: int, data: Any = None) -> selectors.SelectorKey:
        key = selectors.SelectorKey(fileobj, self._fd(fileobj), events, data)
        self._map[key.fd] = key
        return key

    def unregister(self, fileobj: Any) -> selectors.SelectorKey:
        return self._map.pop(self._fd(fileobj))

    def select(self, timeout: float | None = None) -> list[Any]:
        if timeout is None:
            raise ReferenceDeadlock("nothing ready and no timers")
        if timeout > 0:
            # Jump exactly to the next deadline (as SimEventLoop does), not now + timeout,
            # which drifts by float rounding.
            assert self._clock.loop is not None
            self._clock.now = self._clock.loop._scheduled[0]._when  # type: ignore[attr-defined]
        return []

    def get_map(self) -> dict[int, selectors.SelectorKey]:
        return self._map

    def close(self) -> None:
        self._map.clear()


class _SeqTimerHandle(asyncio.TimerHandle):
    __slots__ = ("_seq",)

    def __lt__(self, other: object) -> bool:
        assert isinstance(other, _SeqTimerHandle)
        return (self._when, self._seq) < (other._when, other._seq)


class ReferenceLoop(asyncio.SelectorEventLoop):  # type: ignore[misc,valid-type]
    def __init__(self) -> None:
        self._vclock = _Clock()
        super().__init__(selector=_FakeSelector(self._vclock))
        self._vclock.loop = self
        self._timer_seq = itertools.count()

    @property  # type: ignore[override]
    def _clock_resolution(self) -> float:
        # asyncio treats timers with when < time() + resolution as due. One ulp makes that
        # exactly "when <= now", matching SimEventLoop.
        return math.ulp(self._vclock.now)

    @_clock_resolution.setter
    def _clock_resolution(self, value: float) -> None:
        pass

    # No self-pipe. The stock loop builds one with socket.socketpair(), which on Windows is
    # a real localhost TCP connection: 10,000 loops exhaust ephemeral ports and accept()
    # hangs. Nothing ever wakes this loop from another thread, so it needs none.
    def _make_self_pipe(self) -> None:
        self._ssock = self._csock = None

    def _close_self_pipe(self) -> None:
        pass

    def _write_to_self(self) -> None:
        pass

    def time(self) -> float:
        return self._vclock.now

    def call_at(
        self, when: float, callback: Callable[..., object], *args: Any, context: Any = None
    ) -> asyncio.TimerHandle:
        self._check_closed()
        timer = _SeqTimerHandle(when, callback, args, self, context)
        timer._seq = next(self._timer_seq)
        heapq.heappush(self._scheduled, timer)
        timer._scheduled = True
        return timer


Log = Callable[..., None]
Scenario = Callable[[Log], Awaitable[object]]


def run_logged(
    loop_factory: Callable[[], asyncio.AbstractEventLoop], scenario: Scenario
) -> list[str]:
    """Run ``scenario`` with ``asyncio.run`` on a fresh loop and return its event log."""
    log: list[str] = []

    async def main() -> None:
        loop = asyncio.get_running_loop()
        created: list[weakref.ref[asyncio.Task[Any]]] = []  # weak: never extend lifetimes

        def factory(loop: Any, coro: Any, context: Any = None, **kwargs: Any) -> Any:
            task = asyncio.Task(coro, loop=loop, context=context, **kwargs)
            created.append(weakref.ref(task))
            return task

        loop.set_task_factory(factory)

        def rec(*parts: object) -> None:
            log.append(f"{round(loop.time(), 6):.6f} " + " ".join(map(str, parts)))

        try:
            result = await scenario(rec)
        except BaseException as exc:
            rec("scenario raised", describe(exc))
        else:
            rec("scenario returned", repr(result))
        # asyncio.run cancels leftovers by iterating all_tasks(), a set ordered by memory
        # address: nondeterministic even on asyncio's own loop. Cancel in creation order.
        leftovers = [t for r in created if (t := r()) is not None and not t.done()]
        for t in leftovers:
            t.cancel()
        await asyncio.gather(*leftovers, return_exceptions=True)

    asyncio.run(main(), loop_factory=loop_factory)
    return log


def describe(exc: BaseException) -> str:
    if isinstance(exc, BaseExceptionGroup):
        return f"{type(exc).__name__}[{', '.join(describe(e) for e in exc.exceptions)}]"
    args = ",".join(map(str, exc.args))
    return f"{type(exc).__name__}({args})"
