"""Cookbook: queue consumers that crash, and messages delivered again (docs/cookbook.md)."""

from __future__ import annotations

import asyncio
from typing import Any

import faultbed
from faultbed import Sim

SCHEMA = """
create table accounts (id text primary key, balance integer);
create table processed (message_id text primary key);
insert into accounts values ('acct_1', 0);
"""
CREDITS = [10, 20, 30]


def make_consumer(sim: Sim, queue: Any) -> Any:
    async def consume() -> None:
        while True:
            message = await queue.receive()
            if message is None:
                await asyncio.sleep(0.5)
                continue
            conn = await sim.db.connect()
            try:
                async with conn.transaction("immediate"):
                    # Claim the message in the same transaction as the work it does.
                    claimed = await conn.execute(
                        "insert or ignore into processed values (?)", (message.id,)
                    )
                    if claimed.rowcount:
                        await conn.execute(
                            "update accounts set balance = balance + ? where id = ?",
                            (message.body["amount"], message.body["account"]),
                        )
            finally:
                await conn.close()
            await queue.ack(message)

    return consume


@faultbed.sim_test(faults=faultbed.faults.crashes(0.1))
async def test_every_credit_is_applied_exactly_once(sim: Sim) -> None:
    sim.db.executescript(SCHEMA)
    queue = sim.queue("credits", visibility_timeout=30)
    for amount in CREDITS:
        await queue.send({"account": "acct_1", "amount": amount})

    # Two workers. A crash kills a worker at any I/O; it restarts after a delay, and the
    # message it held becomes visible again after 30 virtual seconds.
    for name in ("worker-a", "worker-b"):
        sim.process(name, make_consumer(sim, queue))
    await sim.wait_until(lambda: len(queue) == 0, timeout=3600)

    balance = sim.db.scalar("select balance from accounts where id = 'acct_1'")
    assert balance == sum(CREDITS), f"balance {balance}, expected {sum(CREDITS)}"
