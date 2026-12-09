"""The simulation facade: one deterministic run of an async program.

Virtual time, choices, determinism patches, processes, the trace, replay and determinism
checks; the ``io`` primitive with fault injection (ADR-0005), side effects, invariants,
quiescence, and simulated infrastructure (KV, queue, DB, HTTP router, ASGI, webhooks).
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import dataclasses
import inspect
import itertools
import platform
import sys
import time
import warnings
from collections import Counter
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NoReturn, TypeVar, overload

from faultbed.core.artifact import Failure, ReplayArtifact
from faultbed.core.choices import BaseChoices, Choice, ReplayChoices, SeededChoices
from faultbed.core.errors import ReplayDivergence, ReplayMismatch, SimulationDeadlock
from faultbed.core.trace import Trace
from faultbed.faults import Faults, IOFaults
from faultbed.invariants import Check
from faultbed.io import aiosqlite_shim
from faultbed.runtime import _compat
from faultbed.runtime.context import CURRENT_PROCESS, Incarnation
from faultbed.runtime.loop import SimEventLoop
from faultbed.runtime.patches import DEFAULT_EPOCH, DeterminismPatches
from faultbed.runtime.process import DEFAULT_RESTART_DELAY, Process, crash_current_process

if TYPE_CHECKING:
    from faultbed.io.asgi import AsgiService, LifespanMode
    from faultbed.io.db import SimDB
    from faultbed.io.event_source import EventSource
    from faultbed.io.http_router import HttpRouter
    from faultbed.io.kv import SimKV
    from faultbed.io.queue import SimQueue

T = TypeVar("T")
Main = Callable[["Sim"], Awaitable[T]]

#: Range of the seed for the patched global ``random``/``os.urandom``, drawn as a choice.
SEED_RANGE = 2**32

_current: Sim | None = None


def current_sim() -> Sim:
    """The simulation that is running now (for helpers such as invariant builders)."""
    if _current is None:
        raise RuntimeError("no faultbed simulation is running")
    return _current


class ResponseLost(ConnectionError):
    """The operation was applied, but its response never reached the caller."""


@dataclass(frozen=True)
class SimConfig:
    """Settings for one simulation run. Saved in replay artifacts."""

    #: Wall-clock time at virtual time 0 (Unix seconds). Default 2025-01-01T00:00:00Z.
    epoch: float = DEFAULT_EPOCH
    #: Make sockets, threads, subprocesses and ``time.sleep`` raise inside the simulation.
    guards: bool = True
    #: Virtual seconds to let tasks finish after they are cancelled at the end of a run.
    teardown_timeout: float = 60.0
    #: Fault rates and latencies for simulated infrastructure.
    faults: Faults = field(default_factory=Faults)
    #: Check invariants after every loop step, not only after steps that changed state.
    paranoid: bool = False

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, doc: dict[str, Any]) -> SimConfig:
        known = {k: v for k, v in doc.items() if k in cls.__dataclass_fields__}
        if isinstance(known.get("faults"), dict):
            known["faults"] = Faults.from_dict(known["faults"])
        return cls(**known)


@dataclass
class SimResult[T]:
    """The outcome of one run: the return value or the failure, the trace and the choices."""

    value: T | None
    failure: Failure | None
    error: BaseException | None
    trace: Trace
    choices: list[Choice]
    virtual_time: float
    config: SimConfig = field(default_factory=SimConfig)

    @property
    def ok(self) -> bool:
        return self.failure is None

    @property
    def trace_hash(self) -> str:
        return self.trace.hexdigest()

    def to_artifact(self, test_id: str) -> ReplayArtifact:
        return ReplayArtifact(
            test_id=test_id,
            choices=list(self.choices),
            trace_hash=self.trace_hash,
            config=self.config.to_dict(),
            failure=self.failure,
        )


@dataclass
class _Eventually:
    name: str
    predicate: Callable[[], bool]
    deadline: float
    done: bool = False


class Sim:
    """A simulated world for one run. Create one per run; :meth:`run` may be called once."""

    def __init__(self, choices: BaseChoices, config: SimConfig | None = None) -> None:
        self.config = config or SimConfig()
        self.faults = self.config.faults
        self.choices = choices
        self.trace = Trace()
        self.loop = SimEventLoop(trace=self.trace)
        self.loop.on_iteration_end = self._after_iteration
        self.processes: dict[str, Process] = {}
        #: How many times each side effect (``sim.effect(key)``) happened.
        self.effects: Counter[str] = Counter()
        #: Every call of a ``@faultbed.tool`` function in this run.
        self.tool_calls: list[Any] = []
        self._pids = itertools.count(100)
        self._failure: Failure | None = None
        self._error: BaseException | None = None
        self._ran = False
        self._closing = False
        self._dirty = False
        self._checks: list[Check] = []
        self._eventually: list[_Eventually] = []
        self._pending: Counter[str] = Counter()
        self._inflight_by_inc: dict[Incarnation, Counter[str]] = {}
        self._quiet_waiters: list[asyncio.Future[None]] = []
        self._components: dict[str, Any] = {}
        self._cleanups: list[Callable[[], None]] = []
        choices.on_choice = self._trace_choice

    # -- basic API for programs under test -------------------------------------------------

    @property
    def now(self) -> float:
        """Current virtual time in seconds."""
        return self.loop.time()

    def process(
        self,
        name: str,
        factory: Callable[[], Awaitable[Any]],
        *,
        restart_delay: Any = DEFAULT_RESTART_DELAY,
        start: bool = True,
    ) -> Process:
        """Create a simulated process running ``factory()``; see :mod:`faultbed.runtime.process`."""
        if name in self.processes:
            raise ValueError(f"a process named {name!r} already exists")
        proc = Process(
            name=name,
            factory=factory,
            loop=self.loop,
            choices=self.choices,
            pids=self._pids,
            restart_delay=restart_delay,
            on_error=self._process_error,
            on_pending=self._pending_hook,
        )
        self.processes[name] = proc
        if start:
            proc.start()
        return proc

    def effect(self, key: str, **detail: Any) -> None:
        """Record an externally visible side effect (a charge, an email, a refund)."""
        self.effects[key] += 1
        self.loop.record("effect", key=key, count=self.effects[key], **detail)
        self._dirty = True

    def mark_dirty(self) -> None:
        """Durable state changed: invariants run after the current loop step."""
        self._dirty = True

    # -- simulated infrastructure (ADR-0005) -----------------------------------------------

    def _component(self, key: str, factory: Callable[[], Any]) -> Any:
        if key not in self._components:
            self._components[key] = factory()
        return self._components[key]

    @property
    def kv(self) -> SimKV:
        from faultbed.io.kv import SimKV

        kv: SimKV = self._component("kv", lambda: SimKV(self))
        return kv

    @property
    def db(self) -> SimDB:
        from faultbed.io.db import SimDB

        db: SimDB = self._component("db", lambda: SimDB(self))
        return db

    @property
    def http(self) -> HttpRouter:
        from faultbed.io.http_router import HttpRouter

        router: HttpRouter = self._component("http", lambda: HttpRouter(self))
        return router

    def queue(self, name: str, *, visibility_timeout: float = 30.0) -> SimQueue:
        from faultbed.io.queue import SimQueue

        q: SimQueue = self._component(
            f"queue:{name}", lambda: SimQueue(self, name, visibility_timeout=visibility_timeout)
        )
        return q

    def asgi(
        self,
        app: Any,
        *,
        workers: int = 1,
        name: str = "api",
        lifespan: LifespanMode = "auto",
    ) -> AsgiService:
        """Serve an ASGI app (or a zero-argument factory) on ``workers`` simulated processes.

        Clients reach it at ``http://<name>.sim``. ``lifespan`` works as in uvicorn: "auto"
        runs the app's startup and shutdown if it supports them, "on" requires it, "off"
        skips them.
        """
        from faultbed.io.asgi import AsgiService

        if f"asgi:{name}" in self._components:
            raise ValueError(f"an ASGI service named {name!r} already exists")
        svc: AsgiService = self._component(
            f"asgi:{name}",
            lambda: AsgiService(self, app, workers=workers, name=name, lifespan=lifespan),
        )
        return svc

    def event_source(self, name: str, *, target: str) -> EventSource:
        from faultbed.io.event_source import EventSource

        src: EventSource = self._component(
            f"events:{name}", lambda: EventSource(self, name, target=target)
        )
        return src

    def on_cleanup(self, fn: Callable[[], None]) -> None:
        """Run ``fn`` after the run (closing files, temporary databases)."""
        self._cleanups.append(fn)

    async def io[R](
        self,
        kind: str,
        effect: Callable[[], R],
        faults: IOFaults,
        *,
        network: bool = False,
    ) -> R:
        """One simulated I/O operation (ADR-0005): latency, crash points, effect, response.

        ``kind`` names the choices (``"<component>.<name>"``). ``effect`` runs atomically at
        one virtual instant; if it raises, the error is the operation's response.
        """
        choices = self.choices
        label = f"io:{kind}"
        owner = self.io_begin(label)
        try:
            await asyncio.sleep(choices.latency(f"{kind}.latency", faults.latency))
            in_process = CURRENT_PROCESS.get() is not None
            if in_process and choices.chance(
                f"{kind}.crash_before_effect", faults.crash_before_effect
            ):
                self.loop.record("fault.crash_before_effect", op=kind)
                await crash_current_process(faults.crash_mode)
            error: BaseException | None = None
            result: R | None = None
            try:
                result = effect()
            except Exception as exc:
                error = exc
            inc = CURRENT_PROCESS.get()
            self.loop.record(
                "io.effect",
                op=kind,
                process=inc.name if inc is not None else None,
                error=type(error).__name__ if error is not None else None,
            )
            self._dirty = True
            if in_process and choices.chance(
                f"{kind}.crash_after_effect", faults.crash_after_effect
            ):
                self.loop.record("fault.crash_after_effect", op=kind)
                await crash_current_process(faults.crash_mode)
            lost = network and choices.chance(f"{kind}.response_lost", faults.response_lost)
            await asyncio.sleep(choices.latency(f"{kind}.latency", faults.latency))
            if lost:
                self.loop.record("fault.response_lost", op=kind)
                raise ResponseLost(f"{kind}: the operation was applied but its response was lost")
            if error is not None:
                raise error
            return result  # type: ignore[return-value]
        finally:
            self.io_end(label, owner)

    # -- pending work and quiescence -------------------------------------------------------

    def io_begin(self, label: str) -> Incarnation | None:
        """An operation started; if the calling process is killed mid-operation, its
        ``finally`` never runs, so the count is drained by a crash hook instead."""
        self._pending[label] += 1
        inc = CURRENT_PROCESS.get()
        if inc is not None:
            counts = self._inflight_by_inc.get(inc)
            if counts is None:
                counts = self._inflight_by_inc[inc] = Counter()

                def drain() -> None:
                    for lbl, n in self._inflight_by_inc.pop(inc, Counter()).items():
                        for _ in range(n):
                            self._done(lbl)

                inc.on_crash.append(drain)
            counts[label] += 1
        return inc

    def io_end(self, label: str, inc: Incarnation | None) -> None:
        if inc is None:
            self._done(label)
            return
        counts = self._inflight_by_inc.get(inc)
        if counts is None:
            return  # already drained by the crash hook
        counts[label] -= 1
        self._done(label)

    def work_started(self, label: str) -> None:
        """Infrastructure scheduled future work (a delivery, a retry): not quiet yet."""
        self._pending[label] += 1

    def work_finished(self, label: str) -> None:
        self._done(label)

    def _done(self, label: str) -> None:
        self._pending[label] -= 1
        if self._pending[label] <= 0:
            del self._pending[label]

    def _pending_hook(self, label: str, delta: int) -> None:
        if delta > 0:
            self.work_started(label)
        else:
            self.work_finished(label)

    @property
    def quiet(self) -> bool:
        return not self._pending

    async def run_until_quiet(self, *, max_virtual_time: float = 600.0) -> None:
        """Wait until no infrastructure work is pending; then run quiescence checks.

        Not reaching quiet within ``max_virtual_time`` virtual seconds is a liveness failure.
        """
        waiter: asyncio.Future[None] = self.loop.create_future()
        self._quiet_waiters.append(waiter)
        try:
            await asyncio.wait_for(asyncio.shield(waiter), timeout=max_virtual_time)
        except TimeoutError:
            pending = ", ".join(f"{k} x{v}" for k, v in sorted(self._pending.items()))
            await self._fail_now(
                "liveness",
                f"not quiet within {max_virtual_time} virtual seconds; pending: {pending}",
            )
        self._check_quiescence()
        if self._failure is not None:
            await self._halt()

    async def wait_until(
        self,
        predicate: Callable[[], bool],
        *,
        timeout: float,  # noqa: ASYNC109 - a virtual-time bound, not a real-time timeout
        poll: float = 1.0,
        name: str = "",
    ) -> None:
        """Poll ``predicate()`` every ``poll`` virtual seconds; a liveness failure after
        ``timeout``. For progress that infrastructure cannot see (a polling worker)."""
        deadline = self.now + timeout
        while not predicate():
            if self.now >= deadline:
                label = name or getattr(predicate, "__name__", "predicate")
                self._record_failure(
                    "liveness",
                    f"wait_until({label}) still false after {timeout} virtual seconds",
                    invariant=label,
                )
                await self._halt()
            await asyncio.sleep(poll)

    def _check_quiescence(self) -> None:
        for check in self._checks:
            if check.when == "quiescence":
                self._run_check(check)
        for ev in self._eventually:
            if not ev.done:
                if ev.predicate():
                    ev.done = True
                else:
                    self._record_failure(
                        "liveness",
                        f"eventually({ev.name}) is still false at quiescence",
                        invariant=ev.name,
                    )

    # -- invariants ------------------------------------------------------------------------

    @overload
    def invariant(self, fn: Check, /) -> Check: ...

    @overload
    def invariant(self, fn: Callable[[], Any], /) -> Callable[[], Any]: ...

    def invariant(self, fn: Any, /) -> Any:
        """Register a safety check (also usable as a decorator); see :mod:`faultbed.invariants`."""
        check = fn if isinstance(fn, Check) else Check(getattr(fn, "__name__", "invariant"), fn)
        self._checks.append(check)
        if check.when == "always":
            self._run_check(check)
        return fn

    def eventually(
        self, predicate: Callable[[], bool], *, within: float, name: str | None = None
    ) -> None:
        """Liveness: ``predicate()`` must be true at quiescence or by ``within`` seconds."""
        label = name or str(getattr(predicate, "__name__", "predicate"))
        ev = _Eventually(label, predicate, self.now + within)
        self._eventually.append(ev)

        def at_deadline() -> None:
            if not ev.done and not self._closing and self._failure is None:
                if ev.predicate():
                    ev.done = True
                else:
                    self._record_failure(
                        "liveness",
                        f"eventually({ev.name}) was still false after {within} virtual seconds",
                        invariant=ev.name,
                    )
                    self.loop.stop()

        self.loop.call_at(ev.deadline, at_deadline, context=contextvars.Context())

    def _run_check(self, check: Check) -> bool:
        try:
            check.fn()
        except AssertionError as exc:
            self._record_failure("invariant", str(exc) or check.name, invariant=check.name)
            return False
        return True

    def _after_iteration(self) -> None:
        if self._closing or self._failure is not None:
            return
        if self._dirty or self.config.paranoid:
            self._dirty = False
            for check in self._checks:
                if check.when == "always" and not self._run_check(check):
                    self.loop.stop()
                    return
        if self._quiet_waiters and not self._pending and not self.loop.has_ready():
            waiters, self._quiet_waiters = self._quiet_waiters, []
            self.loop.record("sim.quiet")
            for w in waiters:
                if not w.done():
                    w.set_result(None)

    # -- running ---------------------------------------------------------------------------

    def run(self, main: Main[T]) -> SimResult[T]:
        global _current
        if self._ran:
            raise RuntimeError("a Sim runs once; create a new Sim for another run")
        if _current is not None:
            raise RuntimeError("another faultbed simulation is already running")
        self._ran = True
        seed = self.choices.choose("sim.seed", SEED_RANGE)
        patches = DeterminismPatches(
            seed=seed, epoch=self.config.epoch, pid=self._current_pid, guards=self.config.guards
        )
        self.loop.on_clock_advance = patches.advance_to
        value: T | None = None
        _current = self
        try:
            with patches:
                self._install_components()
                try:
                    value = self.loop.run_until_complete(self._main(main))
                except SimulationDeadlock as exc:
                    self._fail("deadlock", exc)
                except RuntimeError as exc:
                    if self._failure is None or "stopped before Future completed" not in str(exc):
                        self._fail("exception", exc)
                except Exception as exc:
                    self._fail("exception", exc)
                self._check_replay_consumed()
                if self._failure is None:
                    self._final_checks()
                self._teardown()
                self.loop.record("sim.end", ok=self._failure is None)
                result = SimResult(
                    value=value,
                    failure=self._failure,
                    error=self._error,
                    trace=self.trace,
                    choices=list(self.choices.recorded),
                    virtual_time=self.loop.time(),
                    config=self.config,
                )
                self._bury_zombies()
                self._uninstall_components()
        finally:
            _current = None
            with _quiet_dead_coroutines():
                self.loop.close()
            for fn in reversed(self._cleanups):
                fn()
        stopped = getattr(self.choices, "stopped", None)
        if stopped is not None:
            raise stopped  # Hypothesis overrun: let Hypothesis discard this example
        return result

    def _bury_zombies(self) -> None:
        """Close the coroutines of killed processes, quietly.

        Their cleanup code may schedule work (asyncio.create_task in an except block, say),
        so the loop is marked as running while they close; that work never runs (the
        process is dead) and its tasks are silenced instead of reported as destroyed.
        """
        if not any(p.zombies for p in self.processes.values()):
            return
        _compat.set_running_loop(self.loop)
        try:
            for proc in self.processes.values():
                proc.bury_zombies()
            for task in self.loop.tasks_in_creation_order():
                _compat.silence_destroy_pending(task)
                coro = task.get_coro()
                if coro is not None and hasattr(coro, "close"):
                    with contextlib.suppress(BaseException):
                        coro.close()
        finally:
            _compat.set_running_loop(None)

    async def _main(self, main: Main[T]) -> T:
        return await main(self)

    def _install_components(self) -> None:
        # The HTTP router patches httpx for the run, even if no route is registered yet,
        # so that a stray real request fails with a routing error.
        if self._http_available():
            self.http.install()
        # aiosqlite (directly or under SQLAlchemy) runs its calls as simulated I/O.
        if aiosqlite_shim.available():
            shim = aiosqlite_shim.AiosqliteShim(self)
            shim.install()
            self._components["aiosqlite"] = shim

    def _uninstall_components(self) -> None:
        router = self._components.get("http")
        if router is not None:
            router.uninstall()
        shim = self._components.get("aiosqlite")
        if shim is not None:
            shim.uninstall()

    @staticmethod
    def _http_available() -> bool:
        try:
            import httpx  # noqa: F401
        except ImportError:  # pragma: no cover - httpx is a dependency
            return False
        return True

    def _final_checks(self) -> None:
        for check in self._checks:
            if check.when == "always" and not self._run_check(check):
                return
        for ev in self._eventually:
            if not ev.done and not ev.predicate():
                self._record_failure(
                    "liveness",
                    f"eventually({ev.name}) was never true before the run ended",
                    invariant=ev.name,
                )
                return

    def _teardown(self) -> None:
        """Cancel what is still running (oldest first), then close async generators."""
        self._closing = True
        for proc in self.processes.values():
            proc.closed = True
        zombies = {id(t) for p in self.processes.values() for t in p.zombies}
        leftovers = [t for t in self.loop.tasks_in_creation_order() if id(t) not in zombies]
        for task in leftovers:
            task.cancel()
        try:
            if leftovers:
                self.loop.run_until_complete(
                    asyncio.wait(leftovers, timeout=self.config.teardown_timeout)
                )
            self.loop.run_until_complete(self.loop.shutdown_asyncgens())
        except SimulationDeadlock:
            self.loop.record("sim.teardown_deadlock")
        self._check_divergence()

    # -- failures --------------------------------------------------------------------------

    def _record_failure(self, kind: str, message: str, *, invariant: str | None = None) -> None:
        if self._failure is not None:
            return
        self.loop.record("sim.failure", failure=kind, invariant=invariant)
        self._failure = Failure(
            kind=kind,
            message=message,
            exception_type=None,
            virtual_time=self.loop.time(),
            trace_position=len(self.trace),
            invariant=invariant,
        )

    async def _fail_now(self, kind: str, message: str) -> NoReturn:
        self._record_failure(kind, message)
        await self._halt()

    async def _halt(self) -> NoReturn:
        self.loop.stop()
        await self.loop.create_future()  # never resolves: the run is over
        raise AssertionError("unreachable")  # pragma: no cover

    def _fail(self, kind: str, exc: BaseException) -> None:
        self._check_divergence(exc)
        if self._failure is not None:
            return
        self._error = exc
        self.loop.record("sim.failure", failure=kind, exception=type(exc).__name__)
        self._failure = Failure(
            kind=kind,
            message=str(exc),
            exception_type=type(exc).__name__,
            virtual_time=self.loop.time(),
            trace_position=len(self.trace),
        )

    def _process_error(self, proc: Process, exc: BaseException) -> None:
        if self._failure is None:
            self._error = exc
            self.loop.record("sim.failure", failure="process_error", exception=type(exc).__name__)
            self._failure = Failure(
                kind="process_error",
                message=f"process {proc.name!r} raised {type(exc).__name__}: {exc}",
                exception_type=type(exc).__name__,
                virtual_time=self.loop.time(),
                trace_position=len(self.trace),
            )
            self.loop.stop()

    def _check_divergence(self, exc: BaseException | None = None) -> None:
        if isinstance(exc, ReplayDivergence):
            raise exc
        diverged = getattr(self.choices, "diverged", None)
        if diverged is not None:
            raise diverged

    def _check_replay_consumed(self) -> None:
        if isinstance(self.choices, ReplayChoices) and self.choices.remaining > 0:
            raise ReplayDivergence(
                f"the program made {self.choices.remaining} fewer choices than were recorded"
            )

    # -- hooks -----------------------------------------------------------------------------

    def _trace_choice(self, choice: Choice) -> None:
        self.trace.record(
            "choice", t=self.loop.time(), choice_kind=choice.kind, n=choice.n, value=choice.value
        )

    @staticmethod
    def _current_pid() -> int:
        inc = CURRENT_PROCESS.get()
        return inc.pid if inc is not None else 1

    # -- convenience constructors ----------------------------------------------------------

    @classmethod
    def replay_choices(
        cls, choices: list[Choice], main: Main[T], config: SimConfig | None = None
    ) -> SimResult[T]:
        return cls(ReplayChoices(choices), config).run(main)


@contextlib.contextmanager
def _quiet_dead_coroutines() -> Iterator[None]:
    """While the loop closes, coroutines of killed processes may be finalized (the last
    reference was a dropped handle) and run cleanup that needs a loop. The run is over and
    its trace complete, so only those coroutine-finalization errors and "never awaited"
    warnings are dropped; anything else still reaches the normal hooks."""
    previous = sys.unraisablehook

    def hook(unraisable: Any) -> None:
        if inspect.iscoroutine(unraisable.object):
            return
        previous(unraisable)

    sys.unraisablehook = hook
    try:
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message="coroutine .* was never awaited")
            yield
    finally:
        sys.unraisablehook = previous


def simulate[T](main: Main[T], *, seed: int = 0, config: SimConfig | None = None) -> SimResult[T]:
    """Run ``main(sim)`` once with choices from ``random.Random(seed)``."""
    return Sim(SeededChoices(seed), config).run(main)


def replay[T](
    artifact: ReplayArtifact, main: Main[T], *, config: SimConfig | None = None
) -> SimResult[T]:
    """Re-run ``main`` with the artifact's recorded choices; the trace hash must match.

    Artifacts are shared files, so their configuration is not trusted to weaken safety:
    the guards are always on unless the caller passes ``config`` explicitly.
    """
    recorded_py = artifact.python_version.rsplit(".", 1)[0]
    if recorded_py != platform.python_version().rsplit(".", 1)[0]:
        warnings.warn(
            f"artifact was recorded on Python {artifact.python_version}; replaying on "
            f"{platform.python_version()} may differ",
            stacklevel=2,
        )
    if config is None:
        config = dataclasses.replace(SimConfig.from_dict(artifact.config), guards=True)
    result = Sim.replay_choices(artifact.choices, main, config)
    if result.trace_hash != artifact.trace_hash:
        raise ReplayMismatch(
            f"replay produced trace hash {result.trace_hash[:16]}..., but the artifact "
            f"recorded {artifact.trace_hash[:16]}...: the program or its environment changed"
        )
    return result


@dataclass
class DeterminismReport:
    """The result of :func:`check_determinism`. ``ok`` when every run had the same trace."""

    runs: int
    hashes: Counter[str]
    replay_matches: bool

    @property
    def distinct_hashes(self) -> int:
        return len(self.hashes)

    @property
    def ok(self) -> bool:
        return self.distinct_hashes == 1 and self.replay_matches


def check_determinism(
    main: Main[Any], *, runs: int = 100, seed: int = 0, config: SimConfig | None = None
) -> DeterminismReport:
    """Run ``main`` ``runs`` times with the same seed; also replay the first run's choices.

    Deterministic programs give one distinct trace hash, and the replay matches it.
    """
    hashes: Counter[str] = Counter()
    first: SimResult[Any] | None = None
    for _ in range(runs):
        result = simulate(main, seed=seed, config=config)
        hashes[result.trace_hash] += 1
        if first is None:
            first = result
    assert first is not None
    replayed = Sim.replay_choices(first.choices, main, config)
    return DeterminismReport(
        runs=runs, hashes=hashes, replay_matches=replayed.trace_hash == first.trace_hash
    )


@dataclass
class SweepResult:
    """The result of :func:`sweep`: how many seeds ran and the first that failed, if any."""

    runs: int
    first_failure: SimResult[Any] | None
    failing_seed: int | None
    wall_seconds: float

    @property
    def found(self) -> bool:
        return self.first_failure is not None


def sweep(
    main: Main[Any], *, seeds: int | range = 200, config: SimConfig | None = None
) -> SweepResult:
    """Plain seed sweep: run seeds in order and stop at the first failure."""
    seed_range = range(seeds) if isinstance(seeds, int) else seeds
    start = time.perf_counter()
    runs = 0
    for seed in seed_range:
        runs += 1
        result = simulate(main, seed=seed, config=config)
        if not result.ok:
            return SweepResult(runs, result, seed, time.perf_counter() - start)
    return SweepResult(runs, None, None, time.perf_counter() - start)
