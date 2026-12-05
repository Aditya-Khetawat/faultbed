"""Signup endpoint: BUGGY.

The welcome email is sent from inside the database transaction, before it commits. If the
commit never happens (the worker crashes, or the commit fails), the user does not exist,
but the email has already gone out.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import httpx
from fastapi import FastAPI

from faultbed import Sim

SCHEMA = """
create table users (email text primary key);
create table outbox (id integer primary key, email text, sent integer default 0);
"""
EMAIL_API = "http://email.sim"


def make_app(sim: Sim) -> FastAPI:
    app = FastAPI()

    @app.post("/signup")
    async def signup(email: str) -> dict[str, str]:
        conn = await sim.db.connect()
        try:
            async with conn.transaction():
                await conn.execute("insert into users (email) values (?)", (email,))
                async with httpx.AsyncClient(base_url=EMAIL_API) as mail:
                    r = await mail.post("/send", json={"to": email, "template": "welcome"})
                    r.raise_for_status()
            return {"status": "ok"}
        finally:
            await conn.close()

    return app


def make_relay(sim: Sim) -> Callable[[], Awaitable[None]] | None:
    return None  # no outbox in the buggy version
