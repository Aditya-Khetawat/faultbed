"""The simulation facade: one deterministic run of an async program.

M1 provides the runtime core: virtual time, choices, determinism patches, processes,
trace, replay and determinism checks. Simulated infrastructure (ASGI, HTTP router,
webhooks, queues, KV, DB) attaches to :class:`Sim` in M2.
"""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
import platform
import warnings
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Any, TypeVar

from faultbed.core.artifact import Failure, ReplayArtifact
from faultbed.core.choices import BaseChoices, Choice, ReplayChoices, SeededChoices
from faultbed.core.errors import ReplayDivergence, ReplayMismatch, SimulationDeadlock
from faultbed.core.trace import Trace
from faultbed.runtime.context import CURRENT_PROCESS
from faultbed.runtime.loop import SimEventLoop
from faultbed.runtime.patches import DEFAULT_EPOCH, DeterminismPatches
from faultbed.runtime.process import DEFAULT_RESTART_DELAY, Process

T = TypeVar("T")
Main = Callable[["Sim"], Awaitable[T]]

#: Range of the seed for the patched global ``random``/``os.urandom``, drawn as a choice.
SEED_RANGE = 2**32


@dataclass(frozen=True)
class SimConfig:
    #: Wall-clock time at virtual time 0 (Unix seconds). Default 2025-01-01T00:00:00Z.
    epoch: float = DEFAULT_EPOCH
    #: Make sockets, threads, subprocesses and ``time.sleep`` raise inside the simulation.
    guards: bool = True
    #: Virtual seconds to let tasks finish after they are cancelled at the end of a run.
    teardown_timeout: float = 60.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, doc: dict[str, Any]) -> SimConfig:
        known = {k: v for k, v in doc.items() if k in cls.__dataclass_fields__}
        return cls(**known)


@dataclass
class SimResult[T]:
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


class Sim:
    """A simulated world for one run. Create one per run; :meth:`run` may be called once."""

    def __init__(self, choices: BaseChoices, config: SimConfig | None = None) -> None:
        self.config = config or SimConfig()
        self.choices = choices
        self.trace = Trace()
        self.loop = SimEventLoop(trace=self.trace)
        self.processes: dict[str, Process] = {}
        self._pids = itertools.count(100)
        self._failure: Failure | None = None
        self._error: BaseException | None = None
        self._ran = False
        self._closing = False
        choices.on_choice = self._trace_choice

    # -- API for programs under test -------------------------------------------------------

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
        )
        self.processes[name] = proc
        if start:
            proc.start()
        return proc

    # -- running ---------------------------------------------------------------------------

    def run(self, main: Main[T]) -> SimResult[T]:
        if self._ran:
            raise RuntimeError("a Sim runs once; create a new Sim for another run")
        self._ran = True
        seed = self.choices.choose("sim.seed", SEED_RANGE)
        patches = DeterminismPatches(
            seed=seed, epoch=self.config.epoch, pid=self._current_pid, guards=self.config.guards
        )
        self.loop.on_clock_advance = patches.advance_to
        value: T | None = None
        try:
            with patches:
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
                for proc in self.processes.values():
                    proc.bury_zombies()
        finally:
            self.loop.close()
        return result

    async def _main(self, main: Main[T]) -> T:
        return await main(self)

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
