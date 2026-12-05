"""Webhook handler that charges once per payment_intent.succeeded event: BUGGY.

The "already processed?" check and the inserts are separate statements, each an await.
Two deliveries of the same event (a duplicate, or a retry that overlaps the original)
can both pass the check before either records the event, and both charge.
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
            seen = await conn.fetchone(
                "select 1 from processed_events where event_id = ?", (event["id"],)
            )
            if seen:
                return {"status": "duplicate"}
            intent = event["data"]["object"]
            await conn.execute(
                "insert into charges (payment_intent, amount) values (?, ?)",
                (intent["id"], intent["amount"]),
            )
            await conn.execute("insert or ignore into processed_events values (?)", (event["id"],))
            return {"status": "charged"}
        finally:
            await conn.close()

    return app
