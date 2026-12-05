"""Purchase endpoint: FIXED.

Reserve stock with a conditional atomic decrement and create the order in the same
transaction. If the decrement affects no row, the item is sold out.
"""

from __future__ import annotations

from fastapi import FastAPI, HTTPException

from faultbed import Sim

SCHEMA = """
create table products (id integer primary key, stock integer not null);
create table orders (id integer primary key, product_id integer, buyer text);
insert into products values (1, 1);
"""


def make_app(sim: Sim) -> FastAPI:
    app = FastAPI()

    @app.post("/products/{product_id}/buy")
    async def buy(product_id: int, buyer: str) -> dict[str, str]:
        conn = await sim.db.connect()
        try:
            async with conn.transaction("immediate"):
                reserved = await conn.execute(
                    "update products set stock = stock - 1 where id = ? and stock > 0",
                    (product_id,),
                )
                if reserved.rowcount == 0:
                    raise HTTPException(409, "sold out")
                await conn.execute(
                    "insert into orders (product_id, buyer) values (?, ?)", (product_id, buyer)
                )
            return {"status": "bought"}
        finally:
            await conn.close()

    return app
