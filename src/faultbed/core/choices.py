"""Choices: the unit of replay.

Every nondeterministic decision in a simulation is an integer ``0 <= v < n`` drawn from a
:class:`ChoiceSource` under a ``kind`` label. By convention **index 0 is always the benign
option**: the lowest latency, no fault, the first candidate. Hypothesis shrinks integers
towards 0, so shrinking a failing run also removes faults and delays.

Implementations:

* :class:`SeededChoices`: a ``random.Random(seed)`` stream.
* :class:`HypothesisChoices`: draws through Hypothesis so that failing runs shrink.
* :class:`ReplayChoices`: replays a recorded sequence exactly.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol, runtime_checkable

from faultbed.core import realtime
from faultbed.core.errors import ReplayDivergence

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from hypothesis.strategies import DataObject, SearchStrategy

#: Resolution of :meth:`BaseChoices.chance`: probabilities are multiples of 1/CHANCE_STEPS.
CHANCE_STEPS = 1000


@dataclass(frozen=True, slots=True)
class Choice:
    """One recorded decision."""

    kind: str
    n: int
    value: int


@dataclass(frozen=True, slots=True)
class LatencyDist:
    """A discrete latency distribution in virtual seconds, ascending; index 0 is the fastest.

    Latencies are discrete on purpose (ADR-0001): two operations completing at *exactly* the
    same instant, or just before or after each other, must be reachable outcomes.
    """

    values: tuple[float, ...]

    def __post_init__(self) -> None:
        if not self.values:
            raise ValueError("LatencyDist needs at least one value")
        if any(v < 0 for v in self.values):
            raise ValueError("latencies must be non-negative")
        if any(b < a for a, b in zip(self.values, self.values[1:], strict=False)):
            raise ValueError("latency values must be in ascending order")

    @classmethod
    def uniform(cls, low: float, high: float, steps: int = 64) -> LatencyDist:
        """``steps`` evenly spaced values from ``low`` to ``high`` inclusive."""
        if steps < 1:
            raise ValueError("steps must be >= 1")
        if steps == 1:
            return cls((low,))
        width = (high - low) / (steps - 1)
        return cls((*tuple(low + i * width for i in range(steps - 1)), high))

    @classmethod
    def fixed(cls, value: float) -> LatencyDist:
        return cls((value,))

    @classmethod
    def of(cls, *values: float) -> LatencyDist:
        return cls(tuple(values))

    @property
    def n(self) -> int:
        return len(self.values)

    def value(self, index: int) -> float:
        return self.values[index]


@runtime_checkable
class ChoiceSource(Protocol):
    """Where every nondeterministic decision comes from (ADR-0004).

    ``sim.choices`` is one. Index 0 of a choice is its benign default, which is what
    shrinking moves towards.
    """

    def choose(self, kind: str, n: int) -> int: ...

    def latency(self, kind: str, dist: LatencyDist) -> float: ...

    def chance(self, kind: str, p: float) -> bool: ...


class BaseChoices:
    """Shared behaviour: validation, recording, the ``on_choice`` hook and derived draws."""

    def __init__(self) -> None:
        self.recorded: list[Choice] = []
        self.on_choice: Callable[[Choice], None] | None = None

    def _draw(self, kind: str, n: int) -> int:
        raise NotImplementedError

    def choose(self, kind: str, n: int) -> int:
        """Return an integer in ``range(n)``; ``0`` is the benign option."""
        if n < 1:
            raise ValueError(f"choose({kind!r}, n={n}): need n >= 1")
        value = self._draw(kind, n)
        choice = Choice(kind, n, value)
        self.recorded.append(choice)
        if self.on_choice is not None:
            self.on_choice(choice)
        return value

    def latency(self, kind: str, dist: LatencyDist) -> float:
        return dist.value(self.choose(kind, dist.n))

    def chance(self, kind: str, p: float) -> bool:
        """True with probability ``p`` (to 1/CHANCE_STEPS); choice value 0 means False.

        ``p <= 0`` and ``p >= 1`` are decided without consuming a choice.
        """
        if p <= 0:
            return False
        if p >= 1:
            return True
        threshold = CHANCE_STEPS - max(1, round(p * CHANCE_STEPS))
        return self.choose(kind, CHANCE_STEPS) >= threshold


class SeededChoices(BaseChoices):
    """Choices from a ``random.Random(seed)`` stream."""

    def __init__(self, seed: int) -> None:
        super().__init__()
        self.seed = seed
        self._rng = random.Random(seed)

    def _draw(self, kind: str, n: int) -> int:
        return 0 if n == 1 else self._rng.randrange(n)


class ReplayChoices(BaseChoices):
    """Replays a recorded sequence.

    With :class:`Choice` entries, each call must match the recorded ``kind`` and ``n``, or
    :class:`ReplayDivergence` is raised: the program no longer makes the same decisions.
    With plain integers only the range is checked.
    """

    def __init__(
        self,
        sequence: Sequence[Choice] | Sequence[int],
        *,
        on_exhausted: Literal["error", "zero"] = "error",
    ) -> None:
        super().__init__()
        self._sequence: list[Choice | int] = list(sequence)
        self._pos = 0
        self._on_exhausted = on_exhausted
        #: The first divergence, kept even if the program swallows the exception.
        self.diverged: ReplayDivergence | None = None

    @property
    def remaining(self) -> int:
        return len(self._sequence) - self._pos

    def _draw(self, kind: str, n: int) -> int:
        try:
            return self._replay(kind, n)
        except ReplayDivergence as exc:
            if self.diverged is None:
                self.diverged = exc
            raise

    def _replay(self, kind: str, n: int) -> int:
        pos = self._pos
        if pos >= len(self._sequence):
            if self._on_exhausted == "zero":
                return 0
            raise ReplayDivergence(
                f"choice #{pos} ({kind!r}, n={n}): the recorded sequence is exhausted after "
                f"{len(self._sequence)} choices"
            )
        entry = self._sequence[pos]
        self._pos += 1
        if isinstance(entry, Choice):
            if entry.kind != kind or entry.n != n:
                raise ReplayDivergence(
                    f"choice #{pos}: recorded ({entry.kind!r}, n={entry.n}) but the program "
                    f"asked for ({kind!r}, n={n})"
                )
            value = entry.value
        else:
            value = entry
        if not 0 <= value < n:
            raise ReplayDivergence(f"choice #{pos} ({kind!r}): value {value} out of range {n}")
        return value


class HypothesisChoices(BaseChoices):
    """Draws every choice through Hypothesis, so that Hypothesis can shrink failing runs."""

    def __init__(self, data: DataObject) -> None:
        super().__init__()
        self._data = data
        self._strategies: dict[int, SearchStrategy[int]] = {}
        #: Set when Hypothesis ran out of choice budget (StopTest); re-raised by Sim.run.
        self.stopped: BaseException | None = None

    def _draw(self, kind: str, n: int) -> int:
        if n == 1 or self.stopped is not None:
            return 0
        strategy = self._strategies.get(n)
        if strategy is None:
            from hypothesis import strategies as st

            strategy = self._strategies[n] = st.integers(0, n - 1)
        # Hypothesis times its draws with perf_counter: give it real time (ADR-0002).
        with realtime.suspended():
            try:
                return self._data.draw(strategy, label=kind)
            except BaseException as exc:
                # Hypothesis's StopTest (overrun) must not escape into an asyncio task; the
                # rest of the run gets benign choices and Sim.run re-raises it at the end.
                if type(exc).__name__ != "StopTest":
                    raise
                self.stopped = exc
                return 0


class LenientChoices(BaseChoices):
    """Replays plain values by position, tolerating a changed program path.

    Used by the minimizer: a value larger than the requested range is clamped, and choices
    beyond the end are 0 (the benign default). The choices actually made are recorded as
    usual, so the result can be replayed strictly afterwards.
    """

    def __init__(self, values: Sequence[int]) -> None:
        super().__init__()
        self._values = list(values)
        self._pos = 0

    def _draw(self, kind: str, n: int) -> int:
        pos = self._pos
        self._pos += 1
        if pos >= len(self._values):
            return 0
        return min(self._values[pos], n - 1)


class KeyedChoices(BaseChoices):
    """Answers the k-th choice of each kind from a table; everything else is 0.

    Used by the minimizer: addressing decisions as ``(kind, occurrence)`` instead of by
    position keeps "the crash at the 3rd db.begin" pinned to that operation even when
    other changes reorder the program's draws. Values are clamped to the requested range.
    """

    def __init__(self, table: dict[tuple[str, int], int]) -> None:
        super().__init__()
        self._table = dict(table)
        self._seen: dict[str, int] = {}

    def _draw(self, kind: str, n: int) -> int:
        k = self._seen.get(kind, 0)
        self._seen[kind] = k + 1
        return min(self._table.get((kind, k), 0), n - 1)


def keyed(choices: Sequence[Choice]) -> dict[tuple[str, int], int]:
    """The non-zero decisions of a recorded run as ``{(kind, occurrence): value}``."""
    seen: dict[str, int] = {}
    table: dict[tuple[str, int], int] = {}
    for c in choices:
        k = seen.get(c.kind, 0)
        seen[c.kind] = k + 1
        if c.value:
            table[(c.kind, k)] = c.value
    return table
