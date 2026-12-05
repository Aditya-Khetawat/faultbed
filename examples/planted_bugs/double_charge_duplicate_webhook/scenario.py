"""Scenario: one payment succeeds; the provider delivers the event at least once."""

from __future__ import annotations

from types import ModuleType
from typing import Any

from faultbed import Sim, SimConfig, faults

CONFIG = SimConfig(faults=faults.webhooks(duplicate=0.5, reorder=0.0, crash=0.0, drop=0.0))


def make_main(impl: ModuleType) -> Any:
    async def main(sim: Sim) -> None:
        sim.db.executescript(impl.SCHEMA)
        api = sim.asgi(lambda: impl.make_app(sim), workers=2)
        stripe = sim.event_source("stripe", target=api.url("/webhooks/stripe"))

        @sim.invariant
        def at_most_one_charge() -> None:
            n = sim.db.count("charges", payment_intent="pi_1")
            assert n <= 1, f"payment intent pi_1 charged {n} times"

        await stripe.emit("payment_intent.succeeded", {"id": "pi_1", "amount": 500})
        await sim.run_until_quiet(max_virtual_time=600)
        assert sim.db.count("charges", payment_intent="pi_1") == 1, "pi_1 was never charged"

    return main
