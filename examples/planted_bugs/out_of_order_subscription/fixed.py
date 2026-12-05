"""Subscription webhook handler: FIXED.

Treat the event as a notification only: fetch the subscription's current state from the
provider and store that. Whatever order events arrive in, the last write reflects the
provider's latest state.
"""

from __future__ import annotations

import httpx
from fastapi import FastAPI, Request

from faultbed import Sim

SCHEMA = "create table subscriptions (id text primary key, status text);"
PROVIDER = "http://billing.provider.sim"


def make_app(sim: Sim) -> FastAPI:
    app = FastAPI()

    @app.post("/webhooks/billing")
    async def billing_webhook(request: Request) -> dict[str, str]:
        event = await request.json()
        sub_id = event["data"]["object"]["id"]
        async with httpx.AsyncClient(base_url=PROVIDER) as client:
            current = (await client.get(f"/objects/{sub_id}")).raise_for_status().json()
        conn = await sim.db.connect()
        try:
            await conn.execute(
                "insert into subscriptions (id, status) values (?, ?) "
                "on conflict(id) do update set status = excluded.status",
                (sub_id, current["status"]),
            )
        finally:
            await conn.close()
        return {"status": "ok"}

    return app
