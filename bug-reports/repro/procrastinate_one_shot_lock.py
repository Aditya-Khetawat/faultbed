"""Standalone reproduction (plain asyncio, no faultbed): a one-shot worker with
concurrency > 1 exits leaving jobs that share a lock in 'todo'.

    pip install procrastinate==3.12.0
    python procrastinate_one_shot_lock.py
"""

import asyncio

import procrastinate
from procrastinate.testing import InMemoryConnector


async def main() -> None:
    connector = InMemoryConnector()
    app = procrastinate.App(connector=connector)
    ran = []

    @app.task(queue="q")
    async def work(i: int) -> None:
        ran.append(i)
        await asyncio.sleep(0.2)

    async with app.open_async():
        for i in range(3):
            await work.configure(lock="shared").defer_async(i=i)
        # Equivalent to `procrastinate worker --one-shot --concurrency 2`.
        await app.run_worker_async(queues=["q"], concurrency=2, wait=False, listen_notify=False)
        statuses = sorted((j["id"], j["status"]) for j in connector.jobs.values())

    print("ran:", ran)
    print("statuses after the one-shot worker returned:", statuses)
    left = [job_id for job_id, status in statuses if status == "todo"]
    if left:
        print(
            f"BUG: jobs {left} were never run, although each became runnable while the "
            "worker was still finishing the lock holder."
        )
    else:
        print("all jobs ran")


asyncio.run(main())
