"""Scenario: three invoice messages, two consumers, a 30 s visibility timeout."""

from __future__ import annotations

from types import ModuleType
from typing import Any

from faultbed import Sim, SimConfig, at_most_once, faults

CONFIG = SimConfig(faults=faults.none())
ORDERS = ["o-1", "o-2", "o-3"]


def make_main(impl: ModuleType) -> Any:
    async def main(sim: Sim) -> None:
        queue = sim.queue("invoices", visibility_timeout=30)
        for order in ORDERS:
            sim.invariant(at_most_once(f"invoice:{order}"))
            await queue.send({"order": order})
        for name in ("consumer-a", "consumer-b"):
            sim.process(name, impl.make_consumer(sim))
        await sim.wait_until(lambda: len(queue) == 0, timeout=900)

    return main
