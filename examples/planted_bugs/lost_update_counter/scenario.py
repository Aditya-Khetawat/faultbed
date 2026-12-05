"""Scenario: three clients deposit into the same account at about the same time."""

from __future__ import annotations

import asyncio
from types import ModuleType
from typing import Any

from faultbed import Sim, SimConfig, faults

CONFIG = SimConfig(faults=faults.none())
DEPOSITS = (10, 20, 30)


def make_main(impl: ModuleType) -> Any:
    async def main(sim: Sim) -> None:
        sim.db.executescript(impl.SCHEMA)
        api = sim.asgi(lambda: impl.make_app(sim), workers=2)

        async def client(amount: int) -> None:
            async with api.client() as http:
                r = await http.post("/accounts/1/deposit", params={"amount": amount})
                r.raise_for_status()

        await asyncio.gather(*(client(a) for a in DEPOSITS))
        await sim.run_until_quiet(max_virtual_time=60)
        balance = sim.db.scalar("select balance from accounts where id = 1")
        assert balance == 100 + sum(DEPOSITS), f"lost update: balance {balance}, expected 160"

    return main
