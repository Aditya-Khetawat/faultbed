"""Simulated processes with crash and restart.

``sim.process(name, factory)`` runs ``factory()`` as the root task of a process. Every task
the process spawns is owned by its current :class:`Incarnation` (tracked through a context
variable). A crash:

1. ``mode="kill"`` (kill -9): the incarnation is marked killed and the loop drops every
   callback, timer and task step that belongs to it, so no cleanup code runs.
   ``mode="graceful"``: every owned task is cancelled, so ``finally`` blocks run.
2. discards the incarnation's in-memory objects (nothing references them any more);
3. calls ``factory()`` again after a restart delay chosen by the ChoiceSource.

Durable state (anything created outside the process) survives.
"""

from __future__ import annotations

import asyncio
import contextvars
from typing import TYPE_CHECKING, Any, Literal

from faultbed.core.choices import ChoiceSource, LatencyDist
from faultbed.runtime import _compat
from faultbed.runtime.context import CURRENT_PROCESS, Incarnation

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

    from faultbed.runtime.loop import SimEventLoop

CrashMode = Literal["kill", "graceful"]
DEFAULT_RESTART_DELAY = LatencyDist.uniform(0.1, 5.0, steps=50)


class Process:
    """A simulated OS process: owns the tasks it starts, can crash and restart (ADR-0003).

    Created with ``sim.process(...)``. A kill crash runs no cleanup; a graceful one cancels
    the tasks so cleanup runs. In-memory state is lost either way.
    """

    def __init__(
        self,
        *,
        name: str,
        factory: Callable[[], Awaitable[Any]],
        loop: SimEventLoop,
        choices: ChoiceSource,
        pids: Iterator[int],
        restart_delay: LatencyDist = DEFAULT_RESTART_DELAY,
        on_error: Callable[[Process, BaseException], None] | None = None,
        on_pending: Callable[[str, int], None] | None = None,
    ) -> None:
        self.name = name
        self.factory = factory
        self.restart_delay = restart_delay
        self.incarnation: Incarnation | None = None
        self.incarnations = 0
        self.crashes = 0
        self.errors: list[BaseException] = []
        #: Tasks abandoned by kill -9 crashes, kept alive so that garbage collection cannot
        #: run their cleanup code during the run.
        self.zombies: list[asyncio.Task[Any]] = []
        self.closed = False
        self._loop = loop
        self._choices = choices
        self._pids = pids
        self._on_error = on_error
        self._on_pending = on_pending
        self._restart_pending = False

    @property
    def running(self) -> bool:
        return self.incarnation is not None and self.incarnation.alive

    @property
    def tasks(self) -> list[asyncio.Task[Any]]:
        """Unfinished tasks of the current incarnation, in creation order."""
        if self.incarnation is None:
            return []
        return [t for t in self.incarnation.tasks if not t.done()]

    def start(self) -> None:
        if self._restart_pending:
            self._restart_pending = False
            if self._on_pending is not None:
                self._on_pending(f"restart:{self.name}", -1)
        if self.closed or self.running:
            return
        self.incarnations += 1
        inc = Incarnation(process=self, number=self.incarnations, pid=next(self._pids))
        self.incarnation = inc
        ctx = inc.context
        ctx.run(CURRENT_PROCESS.set, inc)
        self._loop.record("process.start", process=self.name, incarnation=inc.number, pid=inc.pid)
        coro = ctx.run(self._root, inc)
        self._loop.create_task(coro, name=f"{self.name}#{inc.number}", context=ctx)

    async def _root(self, inc: Incarnation) -> None:
        try:
            await self.factory()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.errors.append(exc)
            self._loop.record(
                "process.error",
                process=self.name,
                incarnation=inc.number,
                exception=type(exc).__name__,
            )
            if self._on_error is not None:
                self._on_error(self, exc)
        else:
            # The process exited normally: it is no longer running and cannot crash.
            inc.alive = False
            if self.incarnation is inc:
                self.incarnation = None
            self._loop.record("process.exit", process=self.name, incarnation=inc.number)

    def crash(self, *, mode: CrashMode = "kill", restart: bool = True) -> None:
        """Crash the current incarnation; restart it after a chosen delay if ``restart``."""
        inc = self.incarnation
        if inc is None or not inc.alive:
            return
        self.crashes += 1
        inc.alive = False
        self.incarnation = None
        self._loop.record("process.crash", process=self.name, incarnation=inc.number, mode=mode)
        owned = [t for t in inc.tasks if not t.done()]
        for hook in inc.on_crash:
            hook()
        if mode == "kill":
            inc.killed = True
            self._loop.note_killed_incarnation()
            for task in owned:
                _compat.silence_destroy_pending(task)
            self.zombies.extend(owned)
        else:
            for task in owned:
                task.cancel(f"process {self.name} crashed")
        if restart and not self.closed:
            delay = self._choices.latency(f"process.{self.name}.restart_delay", self.restart_delay)
            self._loop.record("process.restart_scheduled", process=self.name, delay=delay)
            if not self._restart_pending:
                self._restart_pending = True
                if self._on_pending is not None:
                    self._on_pending(f"restart:{self.name}", +1)
            # A fresh context: the restart must not belong to the dead incarnation.
            self._loop.call_later(delay, self.start, context=contextvars.Context())

    def bury_zombies(self) -> None:
        """After a run: close abandoned coroutines quietly (their cleanup runs now, harmlessly)."""
        zombies, self.zombies = self.zombies, []
        for task in zombies:
            coro = task.get_coro()
            try:
                if coro is not None and hasattr(coro, "close"):
                    coro.close()
            except BaseException:
                pass


async def crash_current_process(mode: CrashMode = "kill", *, restart: bool = True) -> None:
    """Crash the process the caller belongs to, right here.

    With ``mode="kill"`` the caller never resumes. With ``mode="graceful"`` it receives
    ``CancelledError`` here, so its cleanup runs.
    """
    inc = CURRENT_PROCESS.get()
    if inc is None:
        raise RuntimeError("crash_current_process() called outside a simulated process")
    inc.process.crash(mode=mode, restart=restart)
    await asyncio.get_running_loop().create_future()  # never resolves
