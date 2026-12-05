"""Scenario: one item left; three buyers hit two workers at about the same time."""

from __future__ import annotations

import asyncio
from types import ModuleType
from typing import Any

from faultbed import Sim, SimConfig, faults

CONFIG = SimConfig(faults=faults.none())


def make_main(impl: ModuleType) -> Any:
    async def main(sim: Sim) -> None:
        sim.db.executescript(impl.SCHEMA)
        api = sim.asgi(lambda: impl.make_app(sim), workers=2)

        @sim.invariant
        def never_oversold() -> None:
            sold = sim.db.count("orders", product_id=1)
            assert sold <= 1, f"sold {sold} units of a product with stock 1"

        async def buyer(name: str) -> int:
            async with api.client() as http:
                r = await http.post("/products/1/buy", params={"buyer": name})
                return r.status_code

        statuses = await asyncio.gather(*(buyer(n) for n in ("ann", "bob", "cy")))
        await sim.run_until_quiet(max_virtual_time=60)
        assert sorted(statuses) == [200, 409, 409], f"unexpected responses {statuses}"

    return main
