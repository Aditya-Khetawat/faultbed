"""The M0 toy program: a few workers, a queue, an event, sleeps and gather.

Run directly to print the trace hash of one simulated run:

    python examples/toy/toy_program.py
"""

from __future__ import annotations

import asyncio
import random

from faultbed.runtime.loop import SimEventLoop


async def main() -> int:
    loop = asyncio.get_running_loop()
    assert isinstance(loop, SimEventLoop)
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
            loop.record("app.produce", item=i)

    async def consumer(name: str) -> None:
        while True:
            item = await queue.get()
            await asyncio.sleep(rng.choice([0.25, 1.0, 3.0]))
            processed.append(item)
            loop.record("app.consume", worker=name, item=item)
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
    loop = SimEventLoop()
    try:
        result = loop.run_until_complete(main())
        return result, loop.trace.hexdigest(), loop.time()
    finally:
        loop.close()


if __name__ == "__main__":
    result, digest, vtime = run_once()
    print(f"result={result} virtual_time={vtime} hash={digest}")
