"""Billing worker: BUGGY.

For each pending order: charge it through the payment API, then mark it paid. If the
process crashes after the charge succeeded but before the update commits, the restarted
worker finds the order still pending and charges it again.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import httpx

from faultbed import Sim

SCHEMA = """
create table orders (id text primary key, amount integer, status text);
insert into orders values ('order-1', 500, 'pending'), ('order-2', 700, 'pending');
"""
PAYMENTS = "http://payments.sim"


def make_worker(sim: Sim) -> Callable[[], Awaitable[None]]:
    async def worker() -> None:
        conn = await sim.db.connect()
        async with httpx.AsyncClient(base_url=PAYMENTS, timeout=10.0) as payments:
            while True:
                pending = await conn.fetchall(
                    "select id, amount from orders where status = 'pending' order by id"
                )
                for order_id, amount in pending:
                    r = await payments.post("/charges", json={"order": order_id, "amount": amount})
                    r.raise_for_status()
                    await conn.execute(
                        "update orders set status = 'paid' where id = ?", (order_id,)
                    )
                await asyncio.sleep(1)

    return worker
