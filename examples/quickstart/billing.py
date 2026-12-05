"""A tiny billing service: charge once per `payment_intent.succeeded` webhook.

It has a classic bug: "already processed?" and the inserts are separate statements, so two
deliveries of the same event can both get past the check. Run the test, watch faultbed
find it, then apply the fix described at the bottom of this file and run it again.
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


# The fix (also in the README): replace the body of the `try:` block above with
#
#            async with conn.transaction("immediate"):
#                claimed = await conn.execute(
#                    "insert or ignore into processed_events values (?)", (event["id"],)
#                )
#                if claimed.rowcount == 0:
#                    return {"status": "duplicate"}
#                intent = event["data"]["object"]
#                await conn.execute(
#                    "insert into charges (payment_intent, amount) values (?, ?)",
#                    (intent["id"], intent["amount"]),
#                )
#            return {"status": "charged"}
