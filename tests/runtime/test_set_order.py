"""Sets of tasks and futures iterate in the same order on every run.

``asyncio.Task`` and ``asyncio.Future`` hash by ``id()``, so a set of them iterates in an
order that follows memory addresses, which differ from run to run. The asyncio docs
recommend keeping background tasks in a set, and libraries then iterate that set (taskiq's
``InMemoryBroker.wait_all`` awaits ``list(self._running_tasks)``). Inside a simulation,
tasks and futures hash by a per-loop creation number instead.
"""

from __future__ import annotations

import asyncio
from typing import Any

from faultbed import Sim, simulate


async def background_set(sim: Sim) -> list[str]:
    tasks: set[asyncio.Task[None]] = set()
    for i in range(16):

        async def work(i: int = i) -> None:
            await asyncio.sleep(0.01 * (i % 3))

        task = asyncio.create_task(work())
        tasks.add(task)
        task.add_done_callback(tasks.discard)
    futures = {asyncio.get_running_loop().create_future() for _ in range(8)}
    order = [t.get_name() for t in tasks]
    for fut in futures:
        fut.set_result(len(order))
        order.append(str(fut.result()))
    for task in list(tasks):
        await task  # awaiting in set order decides when this coroutine resumes
        order.append(f"resumed at {sim.now:.2f}")
    return order


def test_sets_of_tasks_iterate_in_the_same_order_on_every_run() -> None:
    keep: list[Any] = []
    results = set()
    hashes = set()
    for run in range(25):
        # Shift what the allocator hands out next, as other work in a process would.
        keep.append([object() for _ in range(run * 37 % 101)])
        r = simulate(background_set, seed=1)
        assert r.ok, r.failure
        results.add(tuple(r.value))
        hashes.add(r.trace_hash)
    assert len(results) == 1
    assert len(hashes) == 1


def test_eager_tasks_hash_by_creation_number_too() -> None:
    async def main(sim: Sim) -> list[str]:
        loop = asyncio.get_running_loop()
        loop.set_task_factory(asyncio.eager_task_factory)

        async def quick() -> None:
            return None

        tasks = {asyncio.create_task(quick()) for _ in range(10)}
        return [t.get_name() for t in tasks]

    keep: list[Any] = []
    seen = set()
    for run in range(25):
        keep.append([object() for _ in range(run * 53 % 97)])
        r = simulate(main, seed=0)
        assert r.ok, r.failure
        seen.add(tuple(r.value))
    assert len(seen) == 1
