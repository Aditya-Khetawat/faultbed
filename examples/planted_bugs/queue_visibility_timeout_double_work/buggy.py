"""Queue consumers that send invoices: BUGGY.

Each consumer receives a message, does slow work, sends the invoice and acks. When the work
takes longer than the queue's visibility timeout, the message becomes visible again and a
second consumer processes it too: the customer gets two invoices.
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


def make_consumer(sim: Sim) -> Any:
    async def consumer() -> None:
        queue = sim.queue("invoices", visibility_timeout=30)
        while True:
            message = await queue.receive()
            if message is None:
                await asyncio.sleep(1)
                continue
            await process(sim, message)
            await queue.ack(message)

    return consumer
