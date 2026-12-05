"""Scenario: a subscription is created, then activated; events may arrive out of order."""

from __future__ import annotations

import asyncio
from types import ModuleType
from typing import Any

from faultbed import Sim, SimConfig, converges_to, faults

CONFIG = SimConfig(faults=faults.webhooks(duplicate=0.0, reorder=0.4, crash=0.0, drop=0.0))


def make_main(impl: ModuleType) -> Any:
    async def main(sim: Sim) -> None:
        sim.db.executescript(impl.SCHEMA)
        api = sim.asgi(lambda: impl.make_app(sim), workers=2)
        billing = sim.event_source("billing", target=api.url("/webhooks/billing"))

        def local_status() -> str | None:
            return sim.db.scalar("select status from subscriptions where id = 'sub_1'")

        sim.invariant(
            converges_to(
                local_status,
                lambda: billing.objects["sub_1"]["status"],
                name="subscription_status_matches_provider",
            )
        )
        await billing.emit("customer.subscription.created", {"id": "sub_1", "status": "incomplete"})
        await asyncio.sleep(1)
        await billing.emit("customer.subscription.updated", {"id": "sub_1", "status": "active"})
        await sim.run_until_quiet(max_virtual_time=600)

    return main
