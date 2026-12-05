"""The faultbed quickstart: `pytest examples/quickstart` (see the README)."""

from __future__ import annotations

from billing import SCHEMA, make_app  # type: ignore[import-not-found]

import faultbed
from faultbed import Sim


@faultbed.sim_test(examples=200, faults=faultbed.faults.webhooks(duplicate=0.5))
async def test_no_double_charge(sim: Sim) -> None:
    sim.db.executescript(SCHEMA)
    api = sim.asgi(lambda: make_app(sim), workers=2)  # two simulated worker processes
    stripe = sim.event_source("stripe", target=api.url("/webhooks/stripe"))

    @sim.invariant  # checked after every step that changes the database
    def at_most_one_charge() -> None:
        n = sim.db.count("charges", payment_intent="pi_1")
        assert n <= 1, f"pi_1 charged {n} times"

    await stripe.emit("payment_intent.succeeded", {"id": "pi_1", "amount": 500})
    await sim.run_until_quiet(max_virtual_time=600)  # liveness bound, in virtual seconds
    assert sim.db.count("charges", payment_intent="pi_1") == 1
