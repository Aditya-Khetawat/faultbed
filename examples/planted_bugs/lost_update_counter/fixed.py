"""Deposit endpoint: FIXED.

Let the database do the arithmetic in one atomic statement.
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
            await conn.execute(
                "update accounts set balance = balance + ? where id = ?", (amount, account_id)
            )
            balance = await conn.scalar("select balance from accounts where id = ?", (account_id,))
            return {"balance": balance}
        finally:
            await conn.close()

    return app
