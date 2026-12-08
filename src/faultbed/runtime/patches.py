"""Determinism patches and forbidden-API guards, active only while a simulation runs.

* Wall-clock time follows ``epoch + virtual_time`` through time-machine (ADR-0002).
* ``time.monotonic``/``perf_counter`` (and ``_ns``) return ``MONOTONIC_BASE + virtual_time``.
* The global ``random`` instance is seeded. ``os.urandom``, ``SystemRandom``, ``secrets`` and
  ``uuid4`` draw from a seeded stream. ``uuid1`` uses virtual time and a fixed node.
  ``os.getpid`` returns the simulated process id.
* Cyclic garbage collection is paused: collection timing depends on allocation history,
  and finalizers (async generator ``aclose``, task destruction) schedule callbacks.
* Guards make real sockets, DNS, threads, subprocesses, shells and ``time.sleep`` raise
  :class:`UnsupportedInSimulation` instead of escaping the simulation.

Everything is restored exactly on exit, in reverse order.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import gc
import os
import random
import socket
import subprocess
import threading  # faultbed: ignore[FB002] - thread identity checks and guards
import time
import uuid
from typing import TYPE_CHECKING, Any, NoReturn, cast

import time_machine

from faultbed.core import realtime
from faultbed.core.errors import UnsupportedInSimulation
from faultbed.runtime import _compat
from faultbed.runtime.loop import SimTask

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import TracebackType

#: 2025-01-01T00:00:00Z. Wall time inside a simulation is DEFAULT_EPOCH + virtual time.
DEFAULT_EPOCH = 1_735_689_600.0
#: Value of time.monotonic()/perf_counter() at virtual time 0.
MONOTONIC_BASE = 10_000.0

_NS = 1_000_000_000
_active: DeterminismPatches | None = None


def _utc_destination(epoch: float) -> float | dt.datetime:
    """A UTC ``ZoneInfo`` destination when the platform can apply it (sets TZ), else a float."""
    if not time_machine.HAVE_TZSET:
        return epoch
    try:
        from zoneinfo import ZoneInfo

        return dt.datetime.fromtimestamp(epoch, ZoneInfo("UTC"))
    except Exception:
        return epoch


def _guard(name: str, why: str, instead: str) -> Callable[..., NoReturn]:
    def forbidden(*args: Any, **kwargs: Any) -> NoReturn:
        raise UnsupportedInSimulation(
            f"{name} is not allowed inside a faultbed simulation: {why}. {instead}"
        )

    forbidden.__name__ = name.rsplit(".", 1)[-1]
    return forbidden


class DeterminismPatches:
    """Context manager installing all patches for one simulation run."""

    def __init__(
        self,
        *,
        seed: int,
        epoch: float = DEFAULT_EPOCH,
        pid: Callable[[], int] = lambda: 1,
        guards: bool = True,
    ) -> None:
        self.seed = seed
        self.epoch = epoch
        self._pid = pid
        self._guards = guards
        self._now = 0.0
        self._wall_ns = round(epoch * _NS)
        self._restore: list[tuple[object, str, object]] = []
        self._travel: time_machine.travel | None = None
        self._traveller: time_machine.Traveller | None = None
        self._random_state: object = None
        self._gc_was_enabled = False

    # -- clock ---------------------------------------------------------------------------

    def advance_to(self, t: float) -> None:
        """Move all patched clocks to virtual time ``t`` (called by the loop on each jump)."""
        self._now = t
        if self._traveller is not None:
            target = round(self.epoch * _NS) + round(t * _NS)
            delta = target - self._wall_ns
            if delta:
                self._traveller.shift(delta / _NS)
                self._wall_ns = target

    def _monotonic(self) -> float:
        return MONOTONIC_BASE + self._now

    # -- install / restore -----------------------------------------------------------------

    def _set(self, obj: object, attr: str, value: object) -> None:
        self._restore.append((obj, attr, getattr(obj, attr)))
        setattr(obj, attr, value)

    def __enter__(self) -> DeterminismPatches:
        global _active
        if _active is not None:
            raise RuntimeError(
                "faultbed determinism patches are already active (one simulation at a time)"
            )
        _active = self
        try:
            self._install()
        except BaseException:
            self._uninstall()
            _active = None
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        global _active
        try:
            self._uninstall()
        finally:
            _active = None

    def _install(self) -> None:
        # Garbage collection first, so nothing below is collected at a random moment.
        self._gc_was_enabled = gc.isenabled()
        gc.disable()

        # Time.
        self._travel = time_machine.travel(_utc_destination(self.epoch), tick=False)
        self._traveller = self._travel.start()
        real_monotonic, real_monotonic_ns = time.monotonic, time.monotonic_ns
        real_perf, real_perf_ns = time.perf_counter, time.perf_counter_ns

        def monotonic() -> float:
            return real_monotonic() if realtime.is_suspended() else self._monotonic()

        def monotonic_ns() -> int:
            return (
                real_monotonic_ns() if realtime.is_suspended() else round(self._monotonic() * _NS)
            )

        def perf_counter() -> float:
            return real_perf() if realtime.is_suspended() else self._monotonic()

        def perf_counter_ns() -> int:
            return real_perf_ns() if realtime.is_suspended() else round(self._monotonic() * _NS)

        self._set(time, "monotonic", monotonic)
        self._set(time, "monotonic_ns", monotonic_ns)
        self._set(time, "perf_counter", perf_counter)
        self._set(time, "perf_counter_ns", perf_counter_ns)

        # Randomness: one seed feeds the global Random and a separate byte stream.
        self._random_state = random.getstate()
        random.seed(self.seed)
        entropy = random.Random(f"faultbed-entropy-{self.seed}")

        def urandom(n: int) -> bytes:
            return entropy.randbytes(n)

        # Random() / Random.seed(None) seed from C-level OS entropy, not os.urandom.
        real_seed = random.Random.seed

        def seed(rng: random.Random, a: Any = None, version: int = 2) -> None:
            if a is None:
                a = entropy.getrandbits(256)
            real_seed(rng, a, version)

        self._set(random.Random, "seed", seed)
        self._set(os, "urandom", urandom)
        self._set(random, _compat.RANDOM_URANDOM_ATTR, urandom)  # SystemRandom, secrets
        node = entropy.getrandbits(48) | (1 << 40)  # multicast bit: never a real MAC
        self._set(uuid, "getnode", lambda: node)
        self._set(os, "getpid", self._pid)

        # anyio worker threads (Starlette/FastAPI sync endpoints, sync tools in agent
        # frameworks) run inline, as run_in_executor(None, ...) does (brief §5.4).
        hook = _compat.anyio_worker_thread_hook()
        if hook is not None:

            async def run_sync_inline(
                cls: Any, func: Callable[..., Any], args: tuple[Any, ...], *rest: Any, **kw: Any
            ) -> Any:
                return func(*args)

            self._set(hook[0], hook[1], classmethod(run_sync_inline))

        # Eager tasks made by calling asyncio.eager_task_factory directly bypass
        # loop.create_task: give them a deterministic name and hash (SimTask) and let the
        # loop adopt them.
        real_eager = asyncio.eager_task_factory
        sim_eager: Any = asyncio.create_eager_task_factory(cast("Any", SimTask))

        def eager_task_factory(
            loop: Any, coro: Any, *, name: str | None = None, context: Any = None, **kw: Any
        ) -> Any:
            adopt = getattr(loop, "adopt_task", None)
            if adopt is not None and name is None:
                name = loop.next_task_name()
            factory = sim_eager if adopt is not None else real_eager
            task = factory(loop, coro, name=name, context=context, **kw)
            if adopt is not None:
                adopt(task, context)
            return task

        self._set(asyncio, "eager_task_factory", eager_task_factory)

        if self._guards:
            self._install_guards()

    def _install_guards(self) -> None:
        network = "real network I/O escapes the simulation"
        route = "Route HTTP through the simulated ASGI app or the outbound HTTP router."
        self._set(socket, "create_connection", _guard("socket.create_connection", network, route))
        self._set(
            socket,
            "getaddrinfo",
            _guard("socket.getaddrinfo", "DNS lookups are real network I/O", route),
        )
        self._set(socket.socket, "connect", _guard("socket.connect", network, route))
        self._set(socket.socket, "connect_ex", _guard("socket.connect_ex", network, route))
        self._set(
            threading.Thread,
            "start",
            _guard(
                "threading.Thread.start",
                "OS threads run outside the simulated event loop and cannot be made deterministic",
                "Use asyncio tasks; run_in_executor(None, ...) runs functions inline.",
            ),
        )
        proc = "subprocesses run real programs outside the simulation"
        self._set(
            subprocess.Popen, "__init__", _guard("subprocess.Popen", proc, "Fake the command.")
        )
        self._set(os, "system", _guard("os.system", proc, "Fake the command."))
        if hasattr(os, "fork"):
            self._set(
                os, "fork", _guard("os.fork", "forking cannot be simulated", "Use sim.process().")
            )
        real_sleep = time.sleep

        def sleep(seconds: float) -> None:
            if seconds > 0:
                raise UnsupportedInSimulation(
                    "time.sleep is not allowed inside a faultbed simulation: it blocks the "
                    "event loop in real time. Use `await asyncio.sleep(...)`, which follows "
                    "virtual time."
                )
            real_sleep(0)

        self._set(time, "sleep", sleep)

    def _uninstall(self) -> None:
        while self._restore:
            obj, attr, original = self._restore.pop()
            setattr(obj, attr, original)
        if self._random_state is not None:
            random.setstate(self._random_state)  # type: ignore[arg-type]
            self._random_state = None
        if self._travel is not None:
            self._travel.stop()
            self._travel = self._traveller = None
        if self._gc_was_enabled:
            gc.enable()
