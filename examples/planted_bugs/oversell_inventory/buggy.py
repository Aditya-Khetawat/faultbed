"""Purchase endpoint: BUGGY.

Check stock, then create the order and decrement stock in later statements. Two buyers
handled by different workers can both see stock = 1 and both buy the last item.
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
            stock = await conn.scalar("select stock from products where id = ?", (product_id,))
            if stock <= 0:
                raise HTTPException(409, "sold out")
            await conn.execute(
                "insert into orders (product_id, buyer) values (?, ?)", (product_id, buyer)
            )
            await conn.execute("update products set stock = stock - 1 where id = ?", (product_id,))
            return {"status": "bought"}
        finally:
            await conn.close()

    return app
