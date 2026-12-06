"""Report workers sharing a distributed lock: FIXED.

The lock is released in a finally block, so a cancelled job releases it too. It also has
a TTL, so even a crashed holder cannot keep it forever.
"""

from __future__ import annotations

import asyncio
from typing import Any

from faultbed import LatencyDist, Sim

WORK = LatencyDist.uniform(0.5, 8.0, steps=16)
JOB_TIMEOUT = 5.0


async def acquire(sim: Sim, owner: str) -> None:
    while not await sim.kv.set_if_absent("lock:reports", owner, ttl=60):
        await asyncio.sleep(1)


async def run_job(sim: Sim, owner: str, job: int) -> None:
    await acquire(sim, owner)
    try:
        async with asyncio.timeout(JOB_TIMEOUT):
            await asyncio.sleep(sim.choices.latency("report.work", WORK))
            await sim.kv.set(f"report:{job}", "built")
    except TimeoutError:
        await sim.kv.set(f"report:{job}", "timed out")
    finally:
        await sim.kv.delete("lock:reports")


def make_worker(sim: Sim, name: str, jobs: list[int]) -> Any:
    async def worker() -> None:
        for job in jobs:
            await run_job(sim, name, job)

    return worker
