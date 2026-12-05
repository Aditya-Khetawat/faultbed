"""Subscription webhook handler: BUGGY.

It writes whatever status the event carries. Events are not delivered in order, so a
`subscription.created` (status "incomplete") that arrives after `subscription.updated`
(status "active") regresses the local state: the customer shows as not paying while the
provider says active.
"""

from __future__ import annotations

from fastapi import FastAPI, Request

from faultbed import Sim

SCHEMA = "create table subscriptions (id text primary key, status text);"


def make_app(sim: Sim) -> FastAPI:
    app = FastAPI()

    @app.post("/webhooks/billing")
    async def billing_webhook(request: Request) -> dict[str, str]:
        event = await request.json()
        sub = event["data"]["object"]
        conn = await sim.db.connect()
        try:
            await conn.execute(
                "insert into subscriptions (id, status) values (?, ?) "
                "on conflict(id) do update set status = excluded.status",
                (sub["id"], sub["status"]),
            )
        finally:
            await conn.close()
        return {"status": "ok"}

    return app
