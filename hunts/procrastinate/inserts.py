"""Side effect check for procrastinate#1701: one unlocked 0.2 s job, ``concurrency=2``,
``wait=False`` with notifications on, while 8 staggered tasks defer jobs scheduled an hour
ahead (one every 0.5 ms) for 6 s. Prints when the one-shot worker exits.

Usage: FAULTBED_PATCH=<0|1|2|3> python hunts/procrastinate/inserts.py
"""

from __future__ import annotations

import asyncio
import datetime as dt
import os

import patches

patches.install(os.environ.get("FAULTBED_PATCH", "0"))

import procrastinate
from procrastinate import worker as _worker
from procrastinate.testing import InMemoryConnector

from faultbed import simulate

fetches = 0
_inner = _worker.Worker._fetch_job


async def counting_fetch(self, *a, **kw):  # type: ignore[no-untyped-def]
    global fetches
    fetches += 1
    await asyncio.sleep(0.002)  # a query takes time
    return await _inner(self, *a, **kw)


_worker.Worker._fetch_job = counting_fetch


async def main(sim):  # type: ignore[no-untyped-def]
    connector = InMemoryConnector()
    app = procrastinate.App(connector=connector)

    @app.task(queue="q")
    async def work(i: int) -> None:
        await asyncio.sleep(0.2)

    async with app.open_async():
        await work.defer_async(i=0)
        later = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
        loop = asyncio.get_running_loop()
        start = loop.time()

        async def inserter(k: int) -> None:
            await asyncio.sleep(k * 0.0005)  # staggered, so inserts arrive every 0.5 ms
            while loop.time() - start < 6:
                await work.configure(schedule_at=later).defer_async(i=1)
                await asyncio.sleep(0.004)  # 8 inserters: about 2,000 inserts a second

        inserters = [asyncio.create_task(inserter(k)) for k in range(8)]
        await app.run_worker_async(queues=["q"], concurrency=2, wait=False, listen_notify=True)
        exited = loop.time() - start
        for t in inserters:
            t.cancel()
        await asyncio.gather(*inserters, return_exceptions=True)
        return round(exited, 3)


r = simulate(main, seed=0)
print(
    f"mode {os.environ.get('FAULTBED_PATCH', '0')}: worker exited at t={r.value}s "
    f"after {fetches} fetches (failure: {r.failure})"
)
