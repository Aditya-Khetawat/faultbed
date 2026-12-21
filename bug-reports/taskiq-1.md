# Draft: `InMemoryBroker.wait_all()` returns while retries kicked during the wait are still running

**Status: submitted 2026-12-08** as [a comment on taskiq#643](https://github.com/taskiq-python/taskiq/pull/643#issuecomment-7517706779) (text: `taskiq-1-comment.md`). **Confirmed 2026-12-13:** a taskiq maintainer replied "Thanx, Fixed" ([comment](https://github.com/taskiq-python/taskiq/pull/643#issuecomment-7680513028)) and pushed commits to #643. `wait_all()` now waits until no send is in flight and no task is running, the docs say it includes retries enqueued by running tasks, and new tests send a failing task through `wait_all()` and `shutdown()` with both `SimpleRetryMiddleware` and `SmartRetryMiddleware`. #643 is not merged yet. File a separate issue at https://github.com/taskiq-python/taskiq/issues only if #643 is closed without merging.

## Summary

`InMemoryBroker.wait_all()` says it is for tests that "need to await all sent tasks before asserting results". It awaits a snapshot of `_running_tasks` taken when it is called. When a task fails and a retry middleware (`SimpleRetryMiddleware`, or `SmartRetryMiddleware` without a `schedule_source`) re-kicks it, the retry is a new task that is not in the snapshot. So `wait_all()` returns while the retry is still running, and a test that asserts right after it sees the state from before the retry.

## Version

taskiq **0.13.0**. Python 3.12, Windows. `wait_all()` is unchanged on `master` as of 2026-12-08:

```python
to_await = list(self._running_tasks)
for task in to_await:
    await task
```

## Reproduction

`repro/taskiq_wait_all_retry.py` (plain asyncio, no services):

```python
broker = InMemoryBroker(propagate_exceptions=False).with_middlewares(
    SimpleRetryMiddleware(default_retry_count=3)
)


@broker.task(retry_on_error=True)
async def flaky() -> str:  # fails twice, then succeeds
    ...


task = await flaky.kiq()
await broker.wait_all()
# attempts == 2 here; the third attempt is still running
```

Output:

```
attempts when wait_all() returned: 2 (tasks still running: 1)
attempts 0.2 s later: 3, result: 'ok'
BUG: wait_all() returned before the retries finished
```

## Cause

`SimpleRetryMiddleware.on_error` calls `broker.kick(...)` from inside the failing task, so the retry's task is created and added to `_running_tasks` while `wait_all()` is awaiting the snapshot. Nothing awaits it after that.

## Suggested fix

Drain until no unfinished task remains, which is what #643's loop does. A minimal version for the current code:

```python
async def wait_all(self) -> None:
    while pending := [t for t in self._running_tasks if not t.done()]:
        await asyncio.gather(*pending, return_exceptions=True)
```

(The `not t.done()` filter matters. A done task is only removed from `_running_tasks` by its done callback, which has not run yet when `await task` returns without suspending. A plain `while self._running_tasks:` loop can therefore spin without yielding.) Checked locally as a patch: the reproduction then reports 3 attempts when `wait_all()` returns. The faultbed harness below also passes 3,000 seeded runs.

A regression test: the reproduction above, asserting `attempts == 3` right after `wait_all()`. If #643 is the vehicle, this could be added to its tests.

## Replay artifact

`artifacts/taskiq-1-728d4a83.json` (the HTML report next to it shows the trace). This is a shrunk failing run of the faultbed harness, replayable with faultbed from this repository:

```
faultbed replay bug-reports/artifacts/taskiq-1-728d4a83.json --target hunts/taskiq/tq_harness.py:main
```

It needs taskiq 0.13.0 installed. The plain-asyncio reproduction above is the one to post: it needs nothing but taskiq.

## How it was found

faultbed's taskiq harness (`hunts/taskiq/tq_harness.py`) runs the real `InMemoryBroker`, `Receiver` and retry middlewares, with simulated task durations, failures, `timeout` labels and `max_async_tasks`. It checks that no attempt starts after `wait_all()` returns. In 150 seeded runs, 44 started an attempt after `wait_all()` returned, with both `SimpleRetryMiddleware` and `SmartRetryMiddleware`.

## Impact

Mostly in tests: assertions after `wait_all()` can intermittently see a failed attempt's side effects instead of the final ones, depending on timing. `task.wait_result()` is not affected for the retry's final result: with `no_result_on_retry` the failed attempt stores no result, so `wait_result` keeps polling until the retry finishes.
