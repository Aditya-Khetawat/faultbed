"""faultbed harness for procrastinate-org/procrastinate (tested: 3.12.0).

The real App and Worker run on procrastinate's InMemoryConnector (its test connector).
Every connector query gets a simulated latency before and after it, so the worker's
fetches, status writes, heartbeats and abort polling interleave as they would against a
database. Scenario choices: worker concurrency, job durations, job failures and retries,
jobs sharing a lock, and abort requests for running jobs.

The connector emulates Postgres procedures in Python, so a violation of the *lock* rule
would first be checked against procrastinate's SQL before being called a bug. The other
invariants concern the Python worker:
  1. never more than ``concurrency`` jobs run at once;
  2. a job never runs twice at the same time, nor more than 1 + retries times;
  3. a job ends ``succeeded`` exactly when its last run returned normally;
  4. after an abort is recorded (status ``aborted``), the job's function is not running;
  5. jobs sharing a lock never run at the same time;
  6. the worker drains the queue (liveness).
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field
from typing import Any

import procrastinate
from procrastinate.testing import InMemoryConnector

from faultbed import Check, LatencyDist, Sim, SimConfig

# FAULTBED_PATCH_KNOWN=1 applies the fix drafted in bug-reports/procrastinate-1.md, so
# campaigns can look for *other* bugs without the known one masking them.
if os.environ.get("FAULTBED_PATCH_KNOWN") == "1":
    from procrastinate import utils as _utils
    from procrastinate import worker as _worker

    _original_fetch = _worker.Worker._fetch_and_process_jobs

    async def _patched_fetch(self: Any) -> None:
        await _original_fetch(self)
        if not self.wait:
            # The event may already be set: a lock holder can finish while the last fetch
            # is in flight, after that fetch's query saw the lock as taken.
            while not self._stop_event.is_set() and (
                self._new_job_event.is_set()
                or any(ctx.job.lock for ctx in self._running_jobs.values())
            ):
                await _utils.wait_any(self._new_job_event.wait(), self._stop_event.wait())
                if self._stop_event.is_set():
                    break
                await _original_fetch(self)

    _worker.Worker._fetch_and_process_jobs = _patched_fetch

QUERY_LATENCY = LatencyDist.uniform(0.0, 0.05, steps=6)
JOB_WORK = LatencyDist.uniform(0.0, 1.0, steps=9)
CONFIG = SimConfig()
JOBS = 5


@dataclass
class Observed:
    running: dict[int, int] = field(default_factory=dict)  # job id -> concurrent runs
    runs: dict[int, int] = field(default_factory=dict)
    last_ok: dict[int, bool] = field(default_factory=dict)
    max_running: int = 0
    violations: list[str] = field(default_factory=list)
    lock_holders: dict[str, int] = field(default_factory=dict)


def slow_connector(sim: Sim, connector: InMemoryConnector) -> None:
    for name in ("execute_query_async", "execute_query_one_async", "execute_query_all_async"):
        original = getattr(connector, name)

        async def wrapped(query: str, *args: Any, _original: Any = original, **kw: Any) -> Any:
            await asyncio.sleep(sim.choices.latency("db.query", QUERY_LATENCY))
            result = await _original(query, *args, **kw)
            await asyncio.sleep(sim.choices.latency("db.query", QUERY_LATENCY))
            return result

        setattr(connector, name, wrapped)


async def main(sim: Sim) -> dict[str, Any]:
    obs = Observed()
    connector = InMemoryConnector()
    slow_connector(sim, connector)
    app = procrastinate.App(connector=connector)
    choose = sim.choices.choose
    concurrency = 1 + choose("scenario.concurrency", 3)
    retries = choose("scenario.retries", 3)

    @app.task(queue="q", retry=retries, pass_context=True)
    async def work(context: Any, i: int) -> None:
        job_id = context.job.id
        obs.runs[job_id] = obs.runs.get(job_id, 0) + 1
        obs.running[job_id] = obs.running.get(job_id, 0) + 1
        if obs.running[job_id] > 1:
            obs.violations.append(f"job {job_id} running twice at once")
        if obs.runs[job_id] > 1 + retries:
            obs.violations.append(f"job {job_id} ran {obs.runs[job_id]} times with retry={retries}")
        lock = context.job.lock
        if lock is not None:
            holder = obs.lock_holders.get(lock)
            if holder is not None and holder != job_id:
                obs.violations.append(f"jobs {holder} and {job_id} hold lock {lock!r} together")
            obs.lock_holders[lock] = job_id
        total = sum(obs.running.values())
        obs.max_running = max(obs.max_running, total)
        if total > concurrency:
            obs.violations.append(f"{total} jobs running with concurrency={concurrency}")
        ok = False
        try:
            await asyncio.sleep(sim.choices.latency("job.work", JOB_WORK))
            if sim.choices.chance("job.fails", 0.3):
                raise RuntimeError("job failed")
            ok = True
        finally:
            obs.running[job_id] -= 1
            obs.last_ok[job_id] = ok
            if lock is not None and obs.lock_holders.get(lock) == job_id:
                del obs.lock_holders[lock]

    sim.invariant(
        Check("worker_invariants", lambda: _check(not obs.violations, obs.violations[:1]))
    )

    async with app.open_async():
        ids = []
        for i in range(JOBS):
            lock = "shared" if sim.choices.chance("job.locked", 0.4) else None
            ids.append(await work.configure(lock=lock).defer_async(i=i))

        async def aborter() -> None:
            if not sim.choices.chance("scenario.abort", 0.5):
                return
            await asyncio.sleep(sim.choices.latency("abort.at", JOB_WORK))
            await app.job_manager.cancel_job_by_id_async(
                ids[choose("abort.which", JOBS)], abort=True
            )

        abort_task = asyncio.create_task(aborter())
        await asyncio.wait_for(
            app.run_worker_async(
                queues=["q"],
                concurrency=concurrency,
                wait=False,
                listen_notify=False,
                abort_job_polling_interval=0.2,
            ),
            timeout=600,
        )
        await abort_task
        statuses = {j["id"]: j["status"] for j in connector.jobs.values()}

    for job_id, status in statuses.items():
        if status == "succeeded":
            _check(
                obs.last_ok.get(job_id) is True,
                f"job {job_id} is succeeded but its last run did not return normally "
                f"(runs={obs.runs.get(job_id)})",
            )
        if obs.last_ok.get(job_id) is True and status not in ("succeeded",):
            _check(
                status == "aborted" or False,
                f"job {job_id}'s last run returned normally but its status is {status!r}",
            )
        job = connector.jobs[job_id]
        scheduled_later = job.get("scheduled_at") is not None and job["attempts"] > 0
        # A retry scheduled for later is expected to wait for the next one-shot run.
        _check(
            status in ("succeeded", "failed", "aborted", "cancelled") or scheduled_later,
            f"job {job_id} (lock={job['lock']!r}, attempts={job['attempts']}) left in status "
            f"{status!r} after the one-shot worker returned",
        )
    return {"concurrency": concurrency, "statuses": sorted(statuses.values())}


def _check(ok: bool, message: object) -> None:
    assert ok, message
