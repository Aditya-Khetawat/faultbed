"""The naive baseline (brief §8, ADR-0010): the same scenario as an ordinary stress test.

Each run waits in real time and draws every choice from an unseeded random source, and runs
are repeated until one fails or the wall-clock budget is spent. Nothing is searched, shrunk
or replayed. Two variants:

* ``naive``: latency jitter only (``faults.none()``), the concurrency the scenario creates,
  real waits. This is what a hand-written ``asyncio.gather`` stress test exercises.
* ``naive+faults``: the scenario's own fault configuration (crashes, duplicates, reordering,
  lost responses) drawn at random. No plain stress test injects these; it is a generous
  baseline that isolates what virtual time and search add.

The scenarios run on faultbed's loop with its clock held to the wall clock, not on asyncio's
own loop: the planted services are written against faultbed's simulated infrastructure, and
its loop runs callbacks in asyncio's order (ADR-0001). ADR-0010 records this deviation.

    uv run python bench/baseline_naive.py lost_update_counter --budget 30
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import random
import statistics
import time
from typing import Any

from faultbed import Sim, SimConfig, faults
from faultbed.core.choices import SeededChoices
from faultbed.runtime.loop import SimEventLoop

# Captured before any simulation: the determinism patches replace both during a run.
_REAL_SLEEP = time.sleep
_REAL_CLOCK = time.perf_counter
_ENTROPY = random.SystemRandom()


class RealtimeLoop(SimEventLoop):
    """faultbed's loop, but virtual time t is reached no earlier than wall time start + t."""

    def __init__(self, *, deadline: float, **kwargs: Any) -> None:
        self._start = _REAL_CLOCK()
        self._deadline = deadline
        self._inner: Any = None
        self.expired = False
        super().__init__(**kwargs)

    @property  # type: ignore[override]
    def on_clock_advance(self) -> Any:
        return self._wait_then_advance

    @on_clock_advance.setter
    def on_clock_advance(self, fn: Any) -> None:
        self._inner = fn

    def _wait_then_advance(self, t: float) -> None:
        if not self.expired:
            now = _REAL_CLOCK()
            if now >= self._deadline:
                # Budget spent mid-run: finish this run without waiting and discard it.
                self.expired = True
            else:
                _REAL_SLEEP(max(0.0, min(self._start + t, self._deadline) - now))
        if self._inner is not None:
            self._inner(t)


class RealtimeSim(Sim):
    def __init__(self, choices: SeededChoices, config: SimConfig, *, deadline: float) -> None:
        super().__init__(choices, config)
        self.loop.close()
        self.loop = RealtimeLoop(deadline=deadline, trace=self.trace)
        self.loop.on_iteration_end = self._after_iteration


def variant_config(config: SimConfig, variant: str) -> SimConfig:
    if variant == "naive":
        return dataclasses.replace(config, faults=faults.none())
    if variant == "naive+faults":
        return config
    raise ValueError(variant)


def run_baseline(main: Any, config: SimConfig, *, variant: str, budget: float) -> dict[str, Any]:
    """Random real-time runs until the first failure or until ``budget`` seconds pass."""
    cfg = variant_config(config, variant)
    start = _REAL_CLOCK()
    deadline = start + budget
    runs = 0
    run_seconds: list[float] = []
    while _REAL_CLOCK() < deadline:
        t0 = _REAL_CLOCK()
        sim = RealtimeSim(SeededChoices(_ENTROPY.randrange(2**63)), cfg, deadline=deadline)
        result = sim.run(main)
        assert isinstance(sim.loop, RealtimeLoop)
        if sim.loop.expired:
            break  # the budget ran out during this run
        runs += 1
        run_seconds.append(_REAL_CLOCK() - t0)
        if result.failure is not None:
            f = result.failure
            return {
                "variant": variant,
                "found": True,
                "runs": runs,
                "time_to_first": round(_REAL_CLOCK() - start, 3),
                "failure": f"{f.kind}:{f.invariant or f.exception_type}",
                "median_run_seconds": round(statistics.median(run_seconds), 3),
            }
    return {
        "variant": variant,
        "found": False,
        "runs": runs,
        "time_to_first": None,
        "budget_seconds": budget,
        "median_run_seconds": round(statistics.median(run_seconds), 3) if run_seconds else None,
    }


def main() -> None:
    from _planted import planted_bugs

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("bug")
    parser.add_argument("--budget", type=float, default=60.0)
    parser.add_argument("--variant", default="naive", choices=["naive", "naive+faults"])
    args = parser.parse_args()
    bug = next(b for b in planted_bugs() if b.name == args.bug)
    print(json.dumps(run_baseline(bug.buggy, bug.config, variant=args.variant, budget=args.budget)))


if __name__ == "__main__":
    main()
