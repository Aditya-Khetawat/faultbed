"""Signup endpoint with a transactional outbox: FIXED.

The endpoint writes the user and an outbox row in one transaction. A relay process sends
emails only for committed outbox rows and marks them sent. A crash between sending and
marking can send an email twice (at-least-once), but never for a user that does not exist.
"""

from __future__ import annotations

import asyncio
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
                await conn.execute("insert into outbox (email) values (?)", (email,))
            return {"status": "ok"}
        finally:
            await conn.close()

    return app


def make_relay(sim: Sim) -> Callable[[], Awaitable[None]]:
    async def relay() -> None:
        conn = await sim.db.connect()
        async with httpx.AsyncClient(base_url=EMAIL_API) as mail:
            while True:
                rows = await conn.fetchall(
                    "select id, email from outbox where sent = 0 order by id"
                )
                for row_id, email in rows:
                    r = await mail.post("/send", json={"to": email, "template": "welcome"})
                    r.raise_for_status()
                    await conn.execute("update outbox set sent = 1 where id = ?", (row_id,))
                await asyncio.sleep(1)

    return relay
