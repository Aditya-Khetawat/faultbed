# Cookbook

Four common shapes of async service code, each with a faultbed test. Every recipe is a complete, runnable file in [`examples/cookbook/`](../examples/cookbook/). The excerpts below are copied from those files, and `tests/examples/test_cookbook.py` checks three things: each recipe passes as written, each one fails when its fix is taken out, and every excerpt here matches its file.

```
pip install faultbed fastapi openai "sqlalchemy[asyncio]" aiosqlite pytest
pytest examples/cookbook
```

New to faultbed? Start with the [quickstart](../README.md#quickstart-about-five-minutes) and [concepts](concepts.md). The common pattern in every recipe:

1. Build the world in the test: `sim.asgi(...)` for your app, `sim.event_source(...)` for a webhook provider, `sim.queue(...)`, `sim.http.route(...)` for external APIs, `sim.process(...)` for workers that can crash.
2. State what must stay true: `sim.invariant(...)`, `at_most_once(...)`, `converges_to(...)`, or plain `assert`s at the end.
3. Choose faults: `@faultbed.sim_test(faults=...)`. faultbed searches the timings and faults (200 examples by default), and shrinks any failure to the decisions that cause it.

## Webhooks: late, duplicated and out of order

[`test_webhooks.py`](../examples/cookbook/test_webhooks.py). A billing provider sends `customer.subscription.updated` events. Providers deliver at least once: an event can arrive twice, late, or after a newer one, and a first attempt can be lost and retried later. A handler that writes whatever the event says can end with an old status.

The fix is to keep only the newest state. Each event carries the time it was created, and an upsert ignores anything older than what is stored:

```python
            # Keep the newest state only: an older event that arrives late changes nothing.
            await conn.execute(
                "insert into subscriptions (id, status, updated) values (?, ?, ?) "
                "on conflict (id) do update set status = excluded.status, "
                "updated = excluded.updated where excluded.updated > subscriptions.updated",
                (sub["id"], sub["status"], event["created"]),
            )
```

The test runs the FastAPI app on two simulated workers. `sim.event_source` plays the provider and keeps the source of truth (`billing.objects`). `converges_to` checks, once everything is quiet, that our copy matches it:

```python
@faultbed.sim_test(faults=faultbed.faults.webhooks(duplicate=0.3, reorder=0.5, drop=0.2))
async def test_subscription_ends_in_the_providers_state(sim: Sim) -> None:
    sim.db.executescript(SCHEMA)
    api = sim.asgi(lambda: make_app(sim), workers=2)
    billing = sim.event_source("billing", target=api.url("/webhooks/billing"))

    # At quiescence, our copy must equal the provider's source of truth.
    sim.invariant(
        converges_to(
            lambda: sim.db.scalar("select status from subscriptions where id = 'sub_1'"),
            lambda: billing.objects["sub_1"]["status"],
            name="subscription status",
        )
    )

    for status in ("active", "past_due", "canceled"):
        await billing.emit("customer.subscription.updated", {"id": "sub_1", "status": status})
        await asyncio.sleep(1)  # the provider's state changes once a second
    await sim.run_until_quiet(max_virtual_time=600)
```

Without the `where excluded.updated > ...` guard, faultbed reports `did not converge: local state 'active' != source of truth 'canceled'`. It shrinks the failure to two decisions that make one reordering: the first event is held back (`webhooks.billing.reorder`) by a few seconds (`reorder_delay`), so it arrives after the newer ones. The [quickstart](../README.md#quickstart-about-five-minutes) covers the other classic webhook bug, a duplicate delivery charging twice.

Another fix is to ignore the event body and re-fetch the object from the provider. `sim.event_source` serves `GET https://<name>.provider.sim/objects/<id>` for this.

## Queues: crashed consumers and redelivered messages

[`test_queues.py`](../examples/cookbook/test_queues.py). Workers take credit messages from a queue with a 30 s visibility timeout and add them to a balance. A worker can crash after its database commit and before its `ack`. Then the message becomes visible again and another worker applies it a second time.

The fix is to claim the message id in the same transaction as the work:

```python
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
```

The workers run as simulated processes. `faults.crashes(0.1)` kills one at any I/O (database or queue, before or after the effect), restarts it after a delay, and rolls back its open transaction. The test waits until the queue is empty, which can take minutes of virtual time and a fraction of a second of real time:

```python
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
```

Without the claim (`if claimed.rowcount:` replaced by `if True:`), faultbed finds `balance 90, expected 60`. Hundreds of decisions shrink to one: `queue.credits.ack.crash_before_effect`, a worker killed after its commit and before its `ack`. The message reappears 30 virtual seconds later and is applied again.

## Agents: a model that calls a tool twice

[`test_agents.py`](../examples/cookbook/test_agents.py). A support agent is written with the plain OpenAI SDK. It runs a turn's tool calls in parallel, as most agent frameworks do. Models sometimes ask for the same tool call twice in one turn, and here that would mean two refunds.

The agent code needs nothing from faultbed. `@faultbed.tool` only records calls when it runs inside a simulation. The fix is in the tool: an idempotency key derived from the order, not from the call:

```python
@faultbed.tool  # recorded in sim.tool_calls and the trace; a plain function outside a sim
async def send_refund(order_id: str, amount: int) -> str:
    async with httpx.AsyncClient(base_url="https://payments.example") as http:
        r = await http.post(
            "/refunds",
            json={"order": order_id, "amount": amount},
            # One refund per order, however many times the model asks for it.
            headers={"Idempotency-Key": f"refund-{order_id}"},
        )
        return str(r.raise_for_status().json()["id"])
```

In the test, the model is a `ScriptedModel`: a plain function that answers the OpenAI API. No key or network is needed. `req.choose(...)` makes "repeat the tool call" a choice that faultbed explores. The payments API is a route that records the money movement with `sim.effect`, so `at_most_once` can check it:

```python
def support_model(req: ModelRequest) -> Reply:
    """Refund o-1 once, then confirm. Sometimes it asks for the same refund twice in one turn,
    as real models occasionally do: a choice faultbed explores."""
    if req.called("send_refund"):
        return Reply.text(f"Refund {req.result_of('send_refund')} issued.")
    call = ("send_refund", {"order_id": "o-1", "amount": 25})
    return Reply.tools(*[call] * (1 + req.choose("repeat_tool_call", 2)))
```

```python
@faultbed.sim_test
async def test_an_order_is_refunded_at_most_once(sim: Sim) -> None:
    sim.http.route("api.openai.com", ScriptedModel(support_model, name="support"))
    sim.http.route("payments.example", payments_api(sim))
    sim.invariant(at_most_once("refund:o-1"))

    answer = await run_agent(openai.AsyncOpenAI(api_key="sim"), "Please refund order o-1.")
    assert answer.startswith("Refund re_1 issued"), answer
    assert all(c.name == "send_refund" for c in sim.tool_calls)
```

With a fresh key per call (`uuid4()`), faultbed reports `effect 'refund:o-1' happened 2 times`, shrunk to one decision: `model.support.repeat_tool_call = 1`, the model repeated the tool call.

For recorded conversations, use cassettes: record an agent's real model calls once, then replay them offline with an identical trace. For crash-and-resume from a checkpoint, see [`examples/agent_refunds`](../examples/agent_refunds/) and planted bug 8.

## FastAPI + SQLAlchemy

[`test_fastapi_sqlalchemy.py`](../examples/cookbook/test_fastapi_sqlalchemy.py). An unmodified FastAPI app uses SQLAlchemy's async ORM on SQLite through aiosqlite. A coupon has a limited number of uses. The classic version reads the coupon, checks `uses_left`, and decrements it in Python. Two concurrent requests can both read `uses_left = 1`, and both redeem.

The fix is one conditional `UPDATE`, which checks and decrements in a single statement:

```python
        async with sessions() as session, session.begin():
            # Check and decrement in one statement, so two requests cannot both pass.
            result = await session.execute(
                update(Coupon)
                .where(Coupon.code == code, Coupon.uses_left > 0)
                .values(uses_left=Coupon.uses_left - 1)
            )
            if result.rowcount == 0:  # type: ignore[attr-defined]
                raise HTTPException(409, "coupon used up")
            session.add(Redemption(code=code))
```

Inside a simulation, every aiosqlite call is simulated I/O on the loop thread, with latency and crash points ([ADR-0009](adr/0009-aiosqlite-shim.md)). The file, locking and isolation are real SQLite. A run needs its own database, so the test starts each one from an empty file. Four customers try a two-use coupon at once, against three simulated workers:

```python
@faultbed.sim_test
async def test_a_coupon_is_never_overspent(sim: Sim, tmp_path: Path) -> None:
    db = tmp_path / "shop.sqlite3"
    db.unlink(missing_ok=True)  # every run starts from an empty database
    engine = create_async_engine(f"sqlite+aiosqlite:///{db}")
```

With the read-check-write version (`session.get(Coupon, code)`, then `coupon.uses_left -= 1`), the first run already fails: `4 redemptions of a 2-use coupon`. It needs no fault and no unusual timing (zero decisions), because all four requests read the coupon before any of them writes. A plain concurrent test would catch this one too. What faultbed adds is a deterministic replay and the timeline.

Things to know:

- Pytest fixtures such as `tmp_path` work after `sim`. They are created once per test, not once per example.
- SQLite's `busy_timeout` is honoured in virtual time. A writer waiting on a lock does not sleep in real time.
- This is SQLite, not Postgres. Postgres's isolation levels and row locks behave differently, and faultbed makes no claim about them ([limitations](limitations.md)). Drivers that open sockets, such as asyncpg, are refused inside a simulation.
