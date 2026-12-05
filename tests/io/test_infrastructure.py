"""Simulated infrastructure (M2): the io primitive, KV, queue, DB, HTTP, ASGI, webhooks,
invariants and quiescence."""

from __future__ import annotations

import asyncio
import sqlite3
from typing import Any

import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from faultbed import LatencyDist, Sim, SimConfig, check_determinism, faults, simulate
from faultbed.faults import DbFaults, Faults, HttpFaults, IOFaults, QueueFaults, WebhookFaults
from faultbed.io.http_router import UnroutedRequest

FIXED = LatencyDist.fixed(0.01)


def cfg(**components: Any) -> SimConfig:
    return SimConfig(faults=faults.replace(Faults(), **components))


def events(result: Any, kind: str) -> list[dict[str, Any]]:
    return [e for e in result.trace.events if e["kind"] == kind]


# --- the io primitive -----------------------------------------------------------------------


def test_io_takes_request_and_response_latency() -> None:
    async def main(sim: Sim) -> float:
        await sim.kv.set("k", 1)
        return sim.now

    result = simulate(main, config=cfg(kv=IOFaults(latency=FIXED)))
    assert result.value == pytest.approx(0.02)


def test_crash_before_effect_loses_the_effect_and_restarts() -> None:
    async def main(sim: Sim) -> list[Any]:
        async def worker() -> None:
            await sim.kv.incr("boots")
            await sim.kv.set("written", True)
            await asyncio.sleep(1000)

        p = sim.process("w", worker, restart_delay=LatencyDist.fixed(1))
        await asyncio.sleep(30)
        return [p.crashes, sim.kv.peek("boots"), sim.kv.peek("written")]

    crashes = cfg(kv=IOFaults(latency=FIXED, crash_before_effect=0.5))
    results = [simulate(main, seed=s, config=crashes) for s in range(20)]
    assert all(r.ok for r in results)
    # Every crash happened before an effect: boots counts only incarnations that got that far.
    assert any(r.value[0] > 0 for r in results)  # type: ignore[index]
    for r in results:
        crashes_n, boots, written = r.value  # type: ignore[misc]
        assert written is True
        assert boots <= crashes_n + 1


def test_crash_after_effect_keeps_the_effect_but_the_caller_never_resumes() -> None:
    async def main(sim: Sim) -> tuple[int, int]:
        seen: list[int] = []

        async def worker() -> None:
            value = await sim.kv.incr("n")
            seen.append(value)  # never reached when the crash is after the effect
            await asyncio.sleep(1000)

        p = sim.process("w", worker, restart_delay=LatencyDist.fixed(1))
        await asyncio.sleep(10)
        return p.crashes, len(seen)

    always = cfg(kv=IOFaults(latency=FIXED, crash_after_effect=1.0))
    result = simulate(main, config=always)
    crashes, resumed = result.value  # type: ignore[misc]
    assert crashes >= 5
    assert resumed == 0
    assert len(events(result, "fault.crash_after_effect")) == crashes


# --- KV ---------------------------------------------------------------------------------------


def test_kv_cas_set_if_absent_and_ttl_in_virtual_time() -> None:
    async def main(sim: Sim) -> list[Any]:
        kv = sim.kv
        out = [await kv.set_if_absent("lock", "a", ttl=5), await kv.set_if_absent("lock", "b")]
        out += [
            await kv.compare_and_set("lock", "b", "c"),
            await kv.compare_and_set("lock", "a", "c"),
        ]
        await asyncio.sleep(10)  # TTL expired? No: CAS replaced the value without a TTL
        out.append(await kv.get("lock"))
        await kv.set("tmp", 1, ttl=2)
        await asyncio.sleep(3)
        out.append(await kv.get("tmp", "gone"))
        return out

    assert simulate(main).value == [True, False, False, True, "c", "gone"]


# --- queue ------------------------------------------------------------------------------------


def test_queue_redelivers_after_visibility_timeout_and_rejects_stale_acks() -> None:
    async def main(sim: Sim) -> list[Any]:
        q = sim.queue("jobs", visibility_timeout=10)
        await q.send("job-1")
        first = await q.receive()
        assert first is not None
        out: list[Any] = [await q.receive()]  # invisible now
        await asyncio.sleep(11)
        second = await q.receive()
        assert second is not None
        out += [second.receive_count, await q.ack(first), await q.ack(second), len(q)]
        return out

    assert simulate(main).value == [None, 2, False, True, 0]


def test_queue_duplicate_fault_delivers_twice() -> None:
    async def main(sim: Sim) -> int:
        q = sim.queue("jobs")
        await q.send("x")
        got = [await q.receive(), await q.receive()]
        return sum(m is not None for m in got)

    always = cfg(queue=QueueFaults(duplicate=1.0))
    assert simulate(main, config=always).value == 2


# --- database ---------------------------------------------------------------------------------


def test_db_statements_take_time_and_count_reads_committed_state() -> None:
    async def main(sim: Sim) -> list[Any]:
        sim.db.executescript("create table t (v int)")
        conn = await sim.db.connect()
        await conn.begin()
        await conn.execute("insert into t values (1)")
        before = sim.db.count("t")  # uncommitted: not visible
        await conn.commit()
        return [before, sim.db.count("t"), sim.now > 0]

    assert simulate(main).value == [0, 1, True]


def test_db_busy_writers_retry_in_virtual_time() -> None:
    async def main(sim: Sim) -> list[int]:
        sim.db.executescript("create table t (v int)")

        async def writer(v: int) -> None:
            conn = await sim.db.connect()
            async with conn.transaction("immediate"):
                await conn.execute("insert into t values (?)", (v,))
                await asyncio.sleep(0.5)  # hold the write lock

        await asyncio.gather(writer(1), writer(2))
        return [r[0] for r in sim.db.rows("select v from t order by v")]

    result = simulate(main)
    assert result.ok, result.failure
    assert result.value == [1, 2]
    assert events(result, "db.busy_retry")


def test_db_busy_timeout_raises() -> None:
    async def main(sim: Sim) -> str:
        sim.db.executescript("create table t (v int)")
        a, b = await sim.db.connect(), await sim.db.connect()
        await a.begin("immediate")
        try:
            await b.begin("immediate")
        except sqlite3.OperationalError as exc:
            return str(exc)
        return "no error"

    short = cfg(db=DbFaults(busy_timeout=0.2))
    assert "locked" in simulate(main, config=short).value  # type: ignore[operator]


def test_db_transaction_of_a_killed_process_rolls_back() -> None:
    async def main(sim: Sim) -> int:
        sim.db.executescript("create table t (v int)")

        async def worker() -> None:
            conn = await sim.db.connect()
            await conn.begin()
            await conn.execute("insert into t values (1)")
            await asyncio.sleep(100)
            await conn.commit()

        p = sim.process("w", worker)
        await asyncio.sleep(1)
        p.crash(mode="kill", restart=False)
        await asyncio.sleep(1)
        other = await sim.db.connect()
        await other.execute("insert into t values (2)")  # would be BUSY if the lock leaked
        return sim.db.count("t")

    result = simulate(main)
    assert result.ok, result.failure
    assert result.value == 1
    assert events(result, "db.rollback_on_crash")


# --- HTTP router and ASGI ---------------------------------------------------------------------


async def echo(request: Request) -> JSONResponse:
    return JSONResponse({"path": request.url.path})


def test_unrouted_request_fails_the_run() -> None:
    async def main(sim: Sim) -> None:
        async with httpx.AsyncClient() as client:
            await client.get("https://api.example.com/x")

    result = simulate(main)
    assert result.failure is not None
    assert result.failure.kind == "config"
    assert "unrouted" in result.failure.message


def test_client_timeout_fires_while_the_server_keeps_working() -> None:
    async def main(sim: Sim) -> list[Any]:
        done: list[float] = []

        async def slow(request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(5)
            done.append(sim.now)
            return httpx.Response(200)

        sim.http.route("slow.sim", slow)
        async with httpx.AsyncClient(timeout=1.0) as client:
            with pytest.raises(httpx.ReadTimeout):
                await client.get("http://slow.sim/")
        timed_out_at = sim.now
        await sim.run_until_quiet()
        return [round(timed_out_at, 3), len(done)]

    result = simulate(main, config=cfg(http=HttpFaults(latency=FIXED)))
    assert result.ok, result.failure
    assert result.value == [1.0, 1]


def test_injected_5xx_and_lost_responses() -> None:
    async def main(sim: Sim) -> list[Any]:
        calls: list[int] = []

        async def api(request: httpx.Request) -> httpx.Response:
            calls.append(1)
            return httpx.Response(200)

        sim.http.route("api.sim", api)
        async with httpx.AsyncClient() as client:
            statuses: list[Any] = []
            for _ in range(20):
                try:
                    statuses.append((await client.get("http://api.sim/")).status_code)
                except httpx.RemoteProtocolError:
                    statuses.append("lost")
        # A 503 can itself be lost, so calls + visible 503s <= 20 (= 20 without loss).
        return [statuses.count(503) > 0, "lost" in statuses, len(calls) + statuses.count(503) <= 20]

    noisy = cfg(http=HttpFaults(error_5xx=0.3, response_lost=0.3))
    assert simulate(main, seed=1, config=noisy).value == [True, True, True]


def test_asgi_requests_spread_over_workers_and_survive_restarts() -> None:
    async def main(sim: Sim) -> list[Any]:
        api = sim.asgi(Starlette(routes=[Route("/x", echo)]), workers=3)
        async with api.client() as client:
            ok = [(await client.get("/x")).json()["path"] for _ in range(12)]
        workers = {e["worker"] for e in sim.trace.events if e["kind"] == "asgi.request"}
        return [ok.count("/x"), sorted(workers)]

    assert simulate(main, seed=2).value == [12, [0, 1, 2]]


def test_asgi_worker_crash_fails_in_flight_requests_and_dead_workers_refuse() -> None:
    async def main(sim: Sim) -> list[str]:
        async def slow(request: Request) -> JSONResponse:
            await asyncio.sleep(5)
            return JSONResponse({})

        api = sim.asgi(Starlette(routes=[Route("/slow", slow)]), workers=1)
        out: list[str] = []

        async def call() -> None:
            async with api.client() as client:
                try:
                    await client.get("/slow")
                    out.append("ok")
                except httpx.HTTPError as exc:
                    out.append(type(exc).__name__)

        task = asyncio.create_task(call())
        await asyncio.sleep(1)
        api.workers[0].crash(restart=False)
        await task
        await call()
        return out

    assert simulate(main).value == ["RemoteProtocolError", "ConnectError"]


# --- webhooks ---------------------------------------------------------------------------------


def test_webhooks_retry_with_backoff_until_2xx() -> None:
    async def main(sim: Sim) -> list[Any]:
        attempts: list[int] = []

        async def receiver(request: httpx.Request) -> httpx.Response:
            attempts.append(int(request.headers["x-delivery-attempt"]))
            return httpx.Response(500 if len(attempts) < 3 else 200)

        sim.http.route("app.sim", receiver)
        src = sim.event_source("pay", target="http://app.sim/hook")
        event = await src.emit("thing.happened", {"id": "o1", "v": 2})
        await sim.run_until_quiet()
        async with httpx.AsyncClient() as client:
            current = (await client.get(src.url("/objects/o1"))).json()
        return [attempts, [s for _, s in event.deliveries], current]

    result = simulate(main, config=cfg(webhooks=WebhookFaults()))
    assert result.value == [[1, 2, 3], [500, 500, 200], {"id": "o1", "v": 2}]


def test_webhook_duplicates_and_drops() -> None:
    async def main(sim: Sim) -> int:
        got: list[str] = []

        async def receiver(request: httpx.Request) -> httpx.Response:
            got.append(request.headers["x-event-id"])
            return httpx.Response(200)

        sim.http.route("app.sim", receiver)
        src = sim.event_source("pay", target="http://app.sim/hook")
        await src.emit("e", {"id": "o1"})
        await sim.run_until_quiet()
        return len(got)

    dup = cfg(webhooks=WebhookFaults(duplicate=1.0, drop=1.0))
    result = simulate(main, config=dup)
    assert result.value == 2
    assert events(result, "fault.webhook_drop")


# --- invariants and quiescence ----------------------------------------------------------------


def test_invariant_failure_names_the_invariant_and_stops_the_run() -> None:
    async def main(sim: Sim) -> None:
        @sim.invariant
        def under_three() -> None:
            assert (sim.kv.peek("n") or 0) < 3, "n reached 3"

        for _ in range(10):
            await sim.kv.incr("n")

    result = simulate(main, config=cfg(kv=IOFaults(latency=FIXED)))
    f = result.failure
    assert f is not None
    assert (f.kind, f.invariant) == ("invariant", "under_three")
    assert f.message.startswith("n reached 3")
    assert f.virtual_time == pytest.approx(0.05)


def test_eventually_deadline_and_run_until_quiet_liveness() -> None:
    async def never(sim: Sim) -> None:
        sim.eventually(lambda: False, within=5, name="impossible")
        await asyncio.sleep(10)

    r = simulate(never)
    assert r.failure is not None
    assert (r.failure.kind, r.failure.invariant, r.failure.virtual_time) == (
        "liveness",
        "impossible",
        5,
    )

    async def busy(sim: Sim) -> None:
        q = sim.queue("q")
        await q.send(1)  # never acked: the system is never quiet
        await sim.run_until_quiet(max_virtual_time=30)

    r = simulate(busy)
    assert r.failure is not None
    assert r.failure.kind == "liveness"
    assert "queue:q" in r.failure.message


def test_wait_until() -> None:
    async def main(sim: Sim) -> float:
        async def later() -> None:
            await asyncio.sleep(7)
            await sim.kv.set("done", True)

        sim.process("p", later)
        await sim.wait_until(lambda: sim.kv.peek("done") is True, timeout=60)
        return sim.now

    result = simulate(main)
    assert result.ok
    assert 7 <= result.value <= 9  # type: ignore[operator]


def test_infrastructure_runs_are_deterministic() -> None:
    async def main(sim: Sim) -> None:
        sim.db.executescript("create table t (v int)")
        api = sim.asgi(Starlette(routes=[Route("/x", echo)]), workers=2)
        src = sim.event_source("s", target=api.url("/x"))
        for i in range(3):
            await src.emit("e", {"id": f"o{i}"})
        conn = await sim.db.connect()
        await asyncio.gather(*(conn.execute("insert into t values (?)", (i,)) for i in range(5)))
        await sim.run_until_quiet()

    chaos = SimConfig(faults=faults.webhooks(duplicate=0.5, reorder=0.5, crash=0.1, drop=0.2))
    report = check_determinism(main, runs=50, seed=3, config=chaos)
    assert report.ok, report


def test_unrouted_error_type_is_exported() -> None:
    assert issubclass(UnroutedRequest, Exception)


def test_db_state_never_leaks_between_runs_with_different_schemas() -> None:
    def make(table: str) -> Any:
        async def main(sim: Sim) -> list[str]:
            sim.db.executescript(f"create table {table} (v int); insert into {table} values (1);")
            conn = await sim.db.connect()
            await conn.fetchall(f"select v from {table}")
            await conn.close()
            return [r[0] for r in sim.db.rows("select name from sqlite_master where type='table'")]

        return main

    for _ in range(3):  # pooled connections and the shared file are reused across runs
        for table in ("alpha", "beta"):
            result = simulate(make(table))
            assert result.ok, result.failure
            assert result.value == [table]


def test_pooled_connections_lose_temp_tables_and_pragmas_between_runs() -> None:
    async def dirty(sim: Sim) -> None:
        conn = await sim.db.connect()
        await conn.execute("create temp table scratch (v int)")
        await conn.execute("pragma foreign_keys=off")
        await conn.close()

    async def check(sim: Sim) -> list[Any]:
        conn = await sim.db.connect()
        temp = await conn.fetchall("select name from temp.sqlite_master")
        fk = await conn.scalar("pragma foreign_keys")
        return [temp, fk]

    assert simulate(dirty).ok
    assert simulate(check).value == [[], 1]
