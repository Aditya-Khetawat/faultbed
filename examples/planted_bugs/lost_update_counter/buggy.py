"""Deposit endpoint: BUGGY.

Read the balance, compute the new value in Python, write it back: two separate statements
with an await in between. Two concurrent deposits both read the old balance, and one of
the updates is lost.
"""

from __future__ import annotations

from fastapi import FastAPI

from faultbed import Sim

SCHEMA = """
create table accounts (id integer primary key, balance integer not null);
insert into accounts values (1, 100);
"""


def make_app(sim: Sim) -> FastAPI:
    app = FastAPI()

    @app.post("/accounts/{account_id}/deposit")
    async def deposit(account_id: int, amount: int) -> dict[str, int]:
        conn = await sim.db.connect()
        try:
            balance = await conn.scalar("select balance from accounts where id = ?", (account_id,))
            await conn.execute(
                "update accounts set balance = ? where id = ?", (balance + amount, account_id)
            )
            return {"balance": balance + amount}
        finally:
            await conn.close()

    return app
