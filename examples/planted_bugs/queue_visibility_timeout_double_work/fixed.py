"""Queue consumers that send invoices: FIXED.

While a message is being processed, a heartbeat extends its visibility timeout every 10
seconds, so it never reappears to another consumer mid-work.
"""

from __future__ import annotations

import asyncio
from typing import Any

from faultbed import LatencyDist, Sim
from faultbed.io.queue import Message

WORK = LatencyDist.uniform(1.0, 50.0, steps=50)


async def process(sim: Sim, message: Message) -> None:
    await asyncio.sleep(sim.choices.latency("invoice.render", WORK))
    sim.effect(f"invoice:{message.body['order']}")


async def keep_invisible(queue: Any, message: Message) -> None:
    while True:
        await asyncio.sleep(10)
        await queue.extend(message, 30)


def make_consumer(sim: Sim) -> Any:
    async def consumer() -> None:
        queue = sim.queue("invoices", visibility_timeout=30)
        while True:
            message = await queue.receive()
            if message is None:
                await asyncio.sleep(1)
                continue
            heartbeat = asyncio.create_task(keep_invisible(queue, message))
            try:
                await process(sim, message)
            finally:
                heartbeat.cancel()
            await queue.ack(message)

    return consumer
