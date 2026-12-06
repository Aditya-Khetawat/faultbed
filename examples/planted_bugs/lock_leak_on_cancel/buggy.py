"""Report workers sharing a distributed lock: BUGGY.

Each job takes a KV lock, does slow work under a timeout, and releases the lock. The
release is on the success path only: when the timeout cancels the work, the lock is never
released, and every later job waits for it forever.
"""

from __future__ import annotations

import asyncio
from typing import Any

from faultbed import LatencyDist, Sim

WORK = LatencyDist.uniform(0.5, 8.0, steps=16)
JOB_TIMEOUT = 5.0


async def acquire(sim: Sim, owner: str) -> None:
    while not await sim.kv.set_if_absent("lock:reports", owner):
        await asyncio.sleep(1)


async def run_job(sim: Sim, owner: str, job: int) -> None:
    await acquire(sim, owner)
    try:
        async with asyncio.timeout(JOB_TIMEOUT):
            await asyncio.sleep(sim.choices.latency("report.work", WORK))
            await sim.kv.set(f"report:{job}", "built")
        await sim.kv.delete("lock:reports")
    except TimeoutError:
        await sim.kv.set(f"report:{job}", "timed out")


def make_worker(sim: Sim, name: str, jobs: list[int]) -> Any:
    async def worker() -> None:
        for job in jobs:
            await run_job(sim, name, job)

    return worker
