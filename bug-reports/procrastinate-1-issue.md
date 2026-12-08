**Title:** One-shot worker (`wait=False`) with `concurrency > 1` exits leaving jobs that share a lock in `todo`

---

A worker started with `wait=False` (CLI: `procrastinate worker --one-shot`) and `concurrency > 1` can stop while jobs that share a lock are still `todo`, although each of them became runnable before the worker finished. With `concurrency=1`, every job runs.

**Version:** procrastinate 3.12.0 (which includes #1676), Python 3.12. The code involved is unchanged on `main` as of today.

### Reproduction

Plain asyncio with the in-memory connector:

```python
import asyncio

import procrastinate
from procrastinate.testing import InMemoryConnector


async def main() -> None:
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

Observed, every time: `[(1, 'succeeded'), (2, 'todo'), (3, 'todo')]`. With `concurrency=1`, all three succeed.

I haven't been able to run this against PostgreSQL. The behaviour should be the same there, because `procrastinate_fetch_job` skips jobs whose lock is held by a `doing` job, which is the same rule the in-memory connector applies.

### Why it happens

1. With `concurrency=2`, job 1 (lock `shared`) starts. Then `_fetch_and_process_jobs` takes the second slot and fetches. The fetch correctly skips jobs 2 and 3, because their lock is held by a `doing` job, so it returns nothing and the fetch loop ends.
2. In `_run_loop`, with `wait=False`, the worker then sets `_stop_event` straight away ("No job found. Stopping worker because wait=False"), and `_shutdown` waits for job 1.
3. When job 1 completes, `on_job_complete` sets `_new_job_event` (#1676). But the run loop has already decided to stop, so nothing fetches again, and jobs 2 and 3 stay `todo`.

So #1676's wake-up works for long-running workers, but one-shot mode never reaches the code that consumes `_new_job_event`.

### Impact

One-shot workers are typically run from cron, CI or a batch job to "process everything that is queued". With lock-serialised jobs and `--concurrency` above 1, each run processes one job per lock and exits successfully, leaving the rest for the next run. Nothing is lost, but such a run gets less done than one with `--concurrency 1`, which is surprising.

### Possible fix

In one-shot mode, don't stop while a running job could still release a lock. After the fetch loop finds nothing, wait for a running locked job to complete (the `_new_job_event` that #1676 sets), then fetch again. Stop only when all three are true: a fetch found nothing, no running job holds a lock, and `_new_job_event` is not set.

The last condition matters because a lock holder can finish while the final fetch is in flight, after that fetch's query already saw the lock as taken. The holder is then gone from `_running_jobs`, but its event is set. Since `_fetch_and_process_jobs` now clears the event before fetching, the event reliably records that case. A sketch for `_run_loop`:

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

With this applied as a patch on 3.12.0, the reproduction runs all three jobs. A regression test could mirror `test_worker_fetches_job_released_by_lock_without_polling` (#1676), with `wait=False`. (#1697 touches the same lines in `_run_loop`, so the two would need to be reconciled.)

How I found it: testing procrastinate's worker under a deterministic simulator, [faultbed](https://github.com/Aditya-Khetawat/faultbed), with simulated query latency on the in-memory connector. Without the change, 55 of 150 simulated one-shot runs left lock-sharing jobs in `todo`. With it, 3,017 runs had no failures. My first version of the sketch lacked the `_new_job_event.is_set()` check, and it still failed 17 of 3,000 runs, all through that in-flight-fetch race.

