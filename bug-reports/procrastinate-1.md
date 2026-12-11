# Draft: one-shot worker exits leaving jobs that share a lock unprocessed when `concurrency > 1`

**Status: submitted 2026-12-08** as [procrastinate#1701](https://github.com/procrastinate-org/procrastinate/issues/1701) (text: `procrastinate-1-issue.md`; rechecked that day on 3.12.0 and against `main`). Not yet confirmed by a maintainer.

**2026-12-10:** another user reproduced it on PostgreSQL 16.14 (psycopg 3.3.9, `main` at de0a2c0): with `concurrency` 2, 3 or 4 and three jobs sharing a lock, 0 of 20 runs per value finished all jobs (2 left in `todo` each run); `concurrency=1` and unlocked jobs finished 20 of 20. The sketch below fixed every case, but they found a side effect: `job_inserted` notifications also set `_new_job_event`, so its `is_set()` arm keeps a one-shot worker fetching while inserts keep arriving. They suggested a separate "lock released" flag. Checked in faultbed the same day: with that flag (set in `on_job_complete`, cleared before each fetch, `lock is not None`, no second stop check), 0 of 3,000 seeds and 3 searches of 1,000 examples failed; without the flag check, 17 of 3,000 failed through the in-flight-fetch race, so the harness sees it; an insert stream of future jobs kept the sketch's worker alive for its full 6 s, and the flag version exited after its one job, as `main` does.

**2026-12-10:** opened [procrastinate#1703](https://github.com/procrastinate-org/procrastinate/pull/1703) with the flag version and three regression tests (text: `procrastinate-1-pr.md`). Each test fails on the version it guards against: `main`, the fix without its flag check, and the earlier sketch. Against the branch's own source, the faultbed campaign had 0 failing seeds of 3,000 and no failure in 3 searches. Replied on the issue the same day (text: `procrastinate-1-reply.md`).

**2026-12-11:** @joshuavivo ran the branch on PostgreSQL: the three-jobs-one-lock case finished 20 of 20 at concurrency 2, 3 and 4 (main: 0 of 20), and mixed, multi-lock, failing and retrying cases all finished. They found a behaviour change: without a stop request, `shutdown_graceful_timeout` now starts only after the worker's own locked jobs finish, so a lone locked job runs to completion instead of being aborted. This matches `concurrency=1` on main, and it is needed to run jobs waiting on the lock (on main, the holder is aborted and the waiting jobs stay `todo`). **2026-12-12:** explained this on the PR (text: `procrastinate-1-reply-2.md`) and added a paragraph to the PR description (`procrastinate-1-pr-addition.md`), offering to wait only when a `todo` job shares the lock if the maintainers prefer. CI on the PR is waiting for a maintainer to approve it.

## Summary

A worker started with `wait=False` (CLI: `procrastinate worker --one-shot`) and `concurrency > 1` can return while jobs that share a lock are still `todo`, although each of them became runnable before the worker finished. With `concurrency=1` every job runs.

## Version

procrastinate **3.12.0**, the release that includes #1676 ("Wake the worker when a locked job completes"). Python 3.12, Windows. The worker code involved is unchanged on `main` as of 2026-12-08 (worth re-checking before filing).

## Reproduction

`repro/procrastinate_one_shot_lock.py` (plain asyncio, the in-memory connector):

```python
import asyncio
import procrastinate
from procrastinate.testing import InMemoryConnector


async def main():
    connector = InMemoryConnector()
    app = procrastinate.App(connector=connector)

    @app.task(queue="q")
    async def work(i: int) -> None:
        await asyncio.sleep(0.2)

    async with app.open_async():
        for i in range(3):
            await work.configure(lock="shared").defer_async(i=i)
        await app.run_worker_async(queues=["q"], concurrency=2, wait=False, listen_notify=False)
        print(sorted((j["id"], j["status"]) for j in connector.jobs.values()))


asyncio.run(main())
```

Observed (3 runs out of 3): `[(1, 'succeeded'), (2, 'todo'), (3, 'todo')]`.
Expected: all three `succeeded`, as with `concurrency=1` (control run: all three succeed).

A PostgreSQL version is in `repro/procrastinate_one_shot_lock_postgres.py`. **I could not run it (no PostgreSQL available)**, so the Postgres behaviour is inferred from the SQL below. Please run it before filing.

## Why it happens

1. With `concurrency=2`, after job 1 (lock `shared`) starts, `_fetch_and_process_jobs` acquires the second slot and fetches. `procrastinate_fetch_job` rightly skips jobs whose lock is held by a `doing` job (`sql/schema.sql`, the `other_jobs.status = 'doing'` branch of the lock subquery), so the fetch returns nothing and the fetch loop breaks.
2. In `Worker._run_loop`, when `wait` is False, the worker then sets `_stop_event` straight away ("No job found. Stopping worker because wait=False"), and `_shutdown` waits for job 1 to finish.
3. When job 1 completes, `on_job_complete` sets `_new_job_event` (the #1676 fix), but the run loop has already decided to stop, so nothing fetches again. Jobs 2 and 3 stay `todo`.

#1676 fixed this wake-up for long-running workers. One-shot mode never reaches the code that consumes `_new_job_event`.

## Impact

One-shot workers are typically run from cron, CI or a batch job to "process everything that is queued". With lock-serialised jobs and `--concurrency` above 1, each invocation runs only one job per lock and exits successfully, silently leaving the rest. That throughput is lower than `--concurrency 1`, which is surprising. Nothing is lost: the jobs remain `todo` for the next run.

## Suggested fix

In one-shot mode, do not stop while running jobs could release a lock: after the fetch loop finds nothing, wait for a running locked job to complete (the `_new_job_event` that #1676 already sets) and fetch again. Stop only when a fetch finds nothing, no running job holds a lock, *and* `_new_job_event` is not set. The last condition matters: a lock holder can finish while the final fetch is in flight, after that fetch's query already saw the lock as taken. The holder is then gone from `_running_jobs`, but its event is set. A sketch for `_run_loop`:

```python
await self._fetch_and_process_jobs()
if not self.wait:
    while not self._stop_event.is_set() and (
        self._new_job_event.is_set() or any(ctx.job.lock for ctx in self._running_jobs.values())
    ):
        await utils.wait_any(self._new_job_event.wait(), self._stop_event.wait())
        if self._stop_event.is_set():
            break
        await self._fetch_and_process_jobs()
    self._stop_event.set()
```

Checked locally by applying this change as a patch. The reproduction then runs all three jobs. The faultbed harness has no failures in 3,017 seeded runs; without the patch it fails 35 of the first 150. A first version of this sketch left out the `_new_job_event.is_set()` check. That version still failed 17 of 3,000 runs, all through the in-flight-fetch race described above.

A regression test could mirror `test_worker_fetches_job_released_by_lock_without_polling` (#1676) with `wait=False`.

## Replay artifact

`artifacts/procrastinate-1-c3626eb7.json` (the HTML report next to it shows the trace). This is a shrunk failing run of the faultbed harness, replayable with faultbed from this repository:

```
faultbed replay bug-reports/artifacts/procrastinate-1-c3626eb7.json --target hunts/procrastinate/pc_harness.py:main
```

It needs procrastinate 3.12.0 installed. The plain-asyncio reproduction above is the one to attach to the issue: it needs nothing but procrastinate.

## How it was found

faultbed's procrastinate harness (`hunts/procrastinate/pc_harness.py`) runs the real `App`/`Worker` on the in-memory connector with simulated query latency, and checks that a one-shot worker drains the queue. In 150 seeded runs, 55 left lock-sharing jobs in `todo` that had never run. Another 24 runs left *retried* jobs scheduled in the future, which is expected one-shot behaviour and is not part of this report.
