"""The M0 toy program: a few workers, a queue, an event, sleeps and gather.

python examples/toy/toy_program.py                                # one run, prints the hash
faultbed check-determinism examples/toy/toy_program.py:main --runs 10000
"""

from __future__ import annotations

import asyncio
import random

from faultbed import Sim, simulate


async def main(sim: Sim) -> int:
    # A fixed-seed generator owned by the program: not a source of nondeterminism.
    rng = random.Random(1234)
    queue: asyncio.Queue[int] = asyncio.Queue()
    ready = asyncio.Event()
    processed: list[int] = []

    async def producer() -> None:
        await ready.wait()
        for i in range(20):
            await asyncio.sleep(rng.choice([0.0, 0.5, 1.0, 2.5]))
            await queue.put(i)
            sim.loop.record("app.produce", item=i)

    async def consumer(name: str) -> None:
        while True:
            item = await queue.get()
            await asyncio.sleep(rng.choice([0.25, 1.0, 3.0]))
            processed.append(item)
            sim.loop.record("app.consume", worker=name, item=item)
            queue.task_done()

    async def starter() -> None:
        await asyncio.sleep(10)
        ready.set()

    consumers = [asyncio.create_task(consumer(f"c{i}")) for i in range(3)]
    await asyncio.gather(producer(), starter())
    await queue.join()
    for c in consumers:
        c.cancel()
    await asyncio.gather(*consumers, return_exceptions=True)
    return sum(processed)


def run_once() -> tuple[int, str, float]:
    """Run the toy program once; return (result, trace hash, final virtual time)."""
    result = simulate(main, seed=0)
    assert result.ok, result.failure
    assert result.value is not None
    return result.value, result.trace_hash, result.virtual_time


if __name__ == "__main__":
    value, digest, vtime = run_once()
    print(f"result={value} virtual_time={vtime} hash={digest}")
