"""Standalone reproduction (plain asyncio, no faultbed): InMemoryBroker.wait_all() returns
while a retry kicked by SimpleRetryMiddleware is still running.

    pip install taskiq==0.13.0
    python taskiq_wait_all_retry.py
"""

import asyncio

from taskiq import InMemoryBroker, SimpleRetryMiddleware

broker = InMemoryBroker(propagate_exceptions=False).with_middlewares(
    SimpleRetryMiddleware(default_retry_count=3)
)
attempts = 0


@broker.task(retry_on_error=True)
async def flaky() -> str:
    global attempts
    attempts += 1
    await asyncio.sleep(0.01)
    if attempts < 3:
        raise RuntimeError(f"attempt {attempts} failed")
    return "ok"


async def main() -> None:
    await broker.startup()
    task = await flaky.kiq()
    await broker.wait_all()
    after_wait_all = attempts
    still_running = len(broker._running_tasks)
    await asyncio.sleep(0.2)
    result = await task.wait_result(timeout=1)
    await broker.shutdown()
    print(
        f"attempts when wait_all() returned: {after_wait_all} (tasks still running: {still_running})"
    )
    print(f"attempts 0.2 s later: {attempts}, result: {result.return_value!r}")
    if after_wait_all != attempts:
        raise SystemExit("BUG: wait_all() returned before the retries finished")
    print("OK: wait_all() waited for every retry")


asyncio.run(main())
