"""M1 runtime example: a job worker process that crashes and restarts.

A durable job list survives crashes; the worker's in-memory state does not. Latencies,
crash times and restart delays are all choices. The worker also uses wall-clock time,
uuid4 and the global random module, all of which must be deterministic under simulation.

    faultbed run examples/crashy_worker/crashy_worker.py:main --seed 3
    faultbed check-determinism examples/crashy_worker/crashy_worker.py:main --runs 10000
"""

from __future__ import annotations

import asyncio
import datetime as dt
import random
import uuid

from faultbed import LatencyDist, Sim

JOBS = 12
WORK = LatencyDist.uniform(0.05, 2.0, steps=40)
CRASH_AT = LatencyDist.uniform(1.0, 30.0, steps=30)


async def main(sim: Sim) -> dict[str, int]:
    # Durable state: created outside the process, so it survives crashes.
    pending = list(range(JOBS))
    done: dict[int, str] = {}
    executions = {"count": 0}

    async def worker() -> None:
        in_memory_cache: dict[int, str] = {}  # lost on every crash
        while pending:
            job = pending[0]
            await asyncio.sleep(sim.choices.latency("worker.work", WORK))
            executions["count"] += 1
            # Global random on purpose: shows that faultbed's seeded patch makes it replay.
            n = random.randint(0, 999)  # faultbed: ignore[FB005]
            receipt = f"{job}:{uuid.uuid4().hex[:8]}:{n}"
            in_memory_cache[job] = receipt
            done[job] = receipt  # effect applied...
            await asyncio.sleep(0.01)
            pending.pop(0)  # ...then acknowledged; a crash in between repeats the job
            sim.loop.record(
                "app.job_done", job=job, at=dt.datetime.now(dt.UTC).isoformat(), receipt=receipt
            )

    proc = sim.process("worker", worker, restart_delay=LatencyDist.uniform(0.5, 5.0, steps=10))
    for _ in range(sim.choices.choose("crash.count", 4)):
        await asyncio.sleep(sim.choices.latency("crash.at", CRASH_AT))
        proc.crash(mode="kill")
    while pending:
        await asyncio.sleep(1)
    return {
        "jobs": len(done),
        "executions": executions["count"],
        "crashes": proc.crashes,
        "incarnations": proc.incarnations,
    }
