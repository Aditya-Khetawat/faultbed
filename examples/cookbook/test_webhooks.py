"""Cookbook: webhooks that arrive late, twice, or out of order (docs/cookbook.md)."""

from __future__ import annotations

import asyncio

from fastapi import FastAPI, Request

import faultbed
from faultbed import Sim, converges_to

SCHEMA = "create table subscriptions (id text primary key, status text, updated real);"


def make_app(sim: Sim) -> FastAPI:
    app = FastAPI()

    @app.post("/webhooks/billing")
    async def billing_webhook(request: Request) -> dict[str, str]:
        event = await request.json()
        sub = event["data"]["object"]
        conn = await sim.db.connect()
        try:
            # Keep the newest state only: an older event that arrives late changes nothing.
            await conn.execute(
                "insert into subscriptions (id, status, updated) values (?, ?, ?) "
                "on conflict (id) do update set status = excluded.status, "
                "updated = excluded.updated where excluded.updated > subscriptions.updated",
                (sub["id"], sub["status"], event["created"]),
            )
        finally:
            await conn.close()
        return {"status": "ok"}

    return app


@faultbed.sim_test(faults=faultbed.faults.webhooks(duplicate=0.3, reorder=0.5, drop=0.2))
async def test_subscription_ends_in_the_providers_state(sim: Sim) -> None:
    sim.db.executescript(SCHEMA)
    api = sim.asgi(lambda: make_app(sim), workers=2)
    billing = sim.event_source("billing", target=api.url("/webhooks/billing"))

    # At quiescence, our copy must equal the provider's source of truth.
    sim.invariant(
        converges_to(
            lambda: sim.db.scalar("select status from subscriptions where id = 'sub_1'"),
            lambda: billing.objects["sub_1"]["status"],
            name="subscription status",
        )
    )

    for status in ("active", "past_due", "canceled"):
        await billing.emit("customer.subscription.updated", {"id": "sub_1", "status": status})
        await asyncio.sleep(1)  # the provider's state changes once a second
    await sim.run_until_quiet(max_virtual_time=600)
