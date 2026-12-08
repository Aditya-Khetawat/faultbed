"""faultbed harness for taskiq-python/taskiq (tested: 0.13.0).

The real broker machinery runs on taskiq's InMemoryBroker (its local/test broker) with the
real Receiver and retry middlewares. Tasks take simulated time and fail by choice.
Scenario choices: SimpleRetryMiddleware or SmartRetryMiddleware, max_retries, a task
timeout label, receiver concurrency (max_async_tasks).

Invariants:
  1. after ``broker.wait_all()`` returns, no task attempt starts or runs (its docstring:
     "await all sent tasks before asserting results"). Fails on 0.13.0: see
     bug-reports/taskiq-1.md. ``FAULTBED_PATCH_KNOWN=1`` makes ``wait_all`` drain until no
     task is left, so campaigns can look for other bugs;
  2. a task never makes more attempts than its retry budget allows;
  3. a task's stored result reports success exactly when its last attempt succeeded.
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field
from typing import Any

from taskiq import InMemoryBroker, SimpleRetryMiddleware, SmartRetryMiddleware

from faultbed import Check, LatencyDist, Sim, SimConfig

if os.environ.get("FAULTBED_PATCH_KNOWN") == "1":

    async def _drain_all(self: InMemoryBroker) -> None:
        # A retry is kicked before the failed attempt's task finishes, so it is already
        # in the set when that task is done.
        while pending := [t for t in self._running_tasks if not t.done()]:
            await asyncio.gather(*pending, return_exceptions=True)

    InMemoryBroker.wait_all = _drain_all  # type: ignore[method-assign]

WORK = LatencyDist.uniform(0.0, 2.0, steps=9)
CONFIG = SimConfig()
TASKS = 4


@dataclass
class Observed:
    attempts: dict[int, int] = field(default_factory=dict)
    last_ok: dict[int, bool] = field(default_factory=dict)
    after_wait_all: list[str] = field(default_factory=list)
    waited: bool = False


async def main(sim: Sim) -> dict[str, Any]:
    obs = Observed()
    choose = sim.choices.choose
    max_retries = 1 + choose("scenario.max_retries", 3)
    smart = bool(choose("scenario.smart_retry", 2))
    timeout = [None, 1.0][choose("scenario.timeout", 2)]
    concurrency = [None, 1, 2][choose("scenario.max_async_tasks", 3)]

    if smart:
        middleware: Any = SmartRetryMiddleware(
            default_retry_count=max_retries,
            default_retry_label=True,
            default_delay=0.1,
            use_jitter=False,
            use_delay_exponent=False,
        )
    else:
        middleware = SimpleRetryMiddleware(
            default_retry_count=max_retries, default_retry_label=True
        )
    broker = InMemoryBroker(max_async_tasks=concurrency or 30, propagate_exceptions=False)
    broker = broker.with_middlewares(middleware)

    labels: dict[str, Any] = {"retry_on_error": True}
    if timeout is not None:
        labels["timeout"] = timeout

    @broker.task(**labels)
    async def job(i: int) -> int:
        obs.attempts[i] = obs.attempts.get(i, 0) + 1
        if obs.waited:
            obs.after_wait_all.append(f"job {i} attempt {obs.attempts[i]} at t={sim.now:.3f}")
        ok = False
        try:
            await asyncio.sleep(sim.choices.latency("job.work", WORK))
            if sim.choices.chance("job.fails", 0.4):
                raise RuntimeError("job failed")
            ok = True
            return i
        finally:
            obs.last_ok[i] = ok

    sim.invariant(
        Check(
            "attempts_within_budget",
            lambda: _check(
                all(n <= max_retries + 1 for n in obs.attempts.values()),
                f"attempts {obs.attempts} exceed max_retries={max_retries}",
            ),
        )
    )

    await broker.startup()
    tasks = [await job.kiq(i) for i in range(TASKS)]
    await broker.wait_all()
    obs.waited = True
    # Anything still running, or retried, after wait_all() returned shows up now.
    await asyncio.sleep(30)
    _check(
        not obs.after_wait_all,
        f"task attempts ran after broker.wait_all() returned (smart={smart}, "
        f"max_retries={max_retries}): {obs.after_wait_all}",
    )
    for i, task in enumerate(tasks):
        result = await task.wait_result(timeout=5)
        _check(
            result.is_err == (obs.last_ok.get(i) is not True),
            f"task {i}: result is_err={result.is_err} but its last attempt ok={obs.last_ok.get(i)}",
        )
    await broker.shutdown()
    return {"smart": smart, "max_retries": max_retries, "attempts": sorted(obs.attempts.values())}


def _check(ok: bool, message: str) -> None:
    assert ok, message
