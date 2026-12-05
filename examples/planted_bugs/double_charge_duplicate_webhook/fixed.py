"""Webhook handler that charges once per payment_intent.succeeded event: FIXED.

Claim the event and charge in one transaction. The primary key on processed_events makes
the claim atomic: a concurrent duplicate's insert affects 0 rows (or waits for the
writer lock and then sees the committed claim), so only one delivery charges.
"""

from __future__ import annotations

from fastapi import FastAPI, Request

from faultbed import Sim

SCHEMA = """
create table processed_events (event_id text primary key);
create table charges (id integer primary key, payment_intent text, amount integer);
"""


def make_app(sim: Sim) -> FastAPI:
    app = FastAPI()

    @app.post("/webhooks/stripe")
    async def stripe_webhook(request: Request) -> dict[str, str]:
        event = await request.json()
        conn = await sim.db.connect()
        try:
            async with conn.transaction("immediate"):
                claimed = await conn.execute(
                    "insert or ignore into processed_events values (?)", (event["id"],)
                )
                if claimed.rowcount == 0:
                    return {"status": "duplicate"}
                intent = event["data"]["object"]
                await conn.execute(
                    "insert into charges (payment_intent, amount) values (?, ?)",
                    (intent["id"], intent["amount"]),
                )
            return {"status": "charged"}
        finally:
            await conn.close()

    return app
