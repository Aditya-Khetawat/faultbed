"""aiosqlite inside a simulation: no worker thread, one simulated I/O per call (ADR-0009)."""

from __future__ import annotations

import asyncio
import itertools
import sqlite3
from typing import TYPE_CHECKING, Any

import pytest

from faultbed import LatencyDist, Sim, SimConfig, faults, simulate
from faultbed.faults import DbFaults, Faults

if TYPE_CHECKING:
    from pathlib import Path

aiosqlite = pytest.importorskip("aiosqlite")

FIXED = LatencyDist.fixed(0.01)
_runs = itertools.count()


def fresh(tmp_path: Path) -> str:
    return str(tmp_path / f"run{next(_runs)}.sqlite3")


def cfg(**db: Any) -> SimConfig:
    return SimConfig(faults=faults.replace(Faults(), db=DbFaults(**db)))


def test_calls_run_without_a_thread_and_take_virtual_time(tmp_path: Path) -> None:
    path = fresh(tmp_path)

    async def main(sim: Sim) -> list[Any]:
        async with aiosqlite.connect(path) as db:
            await db.execute("create table t (v int)")
            await db.execute("insert into t values (1), (2)")
            await db.commit()
            async with db.execute("select sum(v) from t") as cur:
                row = await cur.fetchone()
        return [row[0], sim.now > 0]

    result = simulate(main, config=cfg(latency=FIXED))  # guards on: a thread would fail
    assert result.ok, result.failure
    assert result.value == [3, True]


def test_busy_writer_waits_in_virtual_time_for_the_lock(tmp_path: Path) -> None:
    path = fresh(tmp_path)

    async def main(sim: Sim) -> list[Any]:
        a = await aiosqlite.connect(path, isolation_level=None)
        b = await aiosqlite.connect(path, isolation_level=None)
        await a.execute("create table t (v int)")
        await a.execute("begin immediate")
        await a.execute("insert into t values (1)")

        async def release() -> None:
            await asyncio.sleep(0.5)
            await a.execute("commit")

        releaser = asyncio.create_task(release())
        await b.execute("insert into t values (2)")  # SQLITE_BUSY until `a` commits
        waited_until = sim.now
        await releaser
        async with b.execute("select count(*) from t") as cur:
            count = (await cur.fetchone())[0]
        await a.close()
        await b.close()
        return [count, waited_until >= 0.5]

    result = simulate(main, seed=1)
    assert result.ok, result.failure
    assert result.value == [2, True]
    assert any(e["kind"] == "db.busy_retry" for e in result.trace.events)


def test_busy_timeout_is_the_apps_own_and_raises(tmp_path: Path) -> None:
    path = fresh(tmp_path)

    async def main(sim: Sim) -> str:
        a = await aiosqlite.connect(path, isolation_level=None)
        b = await aiosqlite.connect(path, isolation_level=None, timeout=0.2)
        await a.execute("create table t (v int)")
        await a.execute("begin immediate")
        t0 = sim.now
        try:
            await b.execute("insert into t values (2)")
        except sqlite3.OperationalError as exc:
            waited = sim.now - t0  # the 0.2 s budget plus the last attempt's latency
            return f"{exc}; waited {'0.2-0.3' if 0.2 <= waited < 0.3 else waited} s"
        finally:
            await a.execute("rollback")
            await a.close()
            await b.close()
        return "no error"

    result = simulate(main, seed=0)
    assert result.ok, result.failure
    assert result.value == "database is locked; waited 0.2-0.3 s"


def test_read_modify_write_race_is_reachable_and_replays(tmp_path: Path) -> None:
    async def main(sim: Sim) -> int:
        path = fresh(tmp_path)
        setup = await aiosqlite.connect(path)
        await setup.execute("create table acct (balance int)")
        await setup.execute("insert into acct values (100)")
        await setup.commit()
        await setup.close()

        async def withdraw() -> None:
            await asyncio.sleep(
                sim.choices.latency("start", LatencyDist.uniform(0.0, 0.2, steps=5))
            )
            async with aiosqlite.connect(path) as db:
                async with db.execute("select balance from acct") as cur:
                    (balance,) = await cur.fetchone()
                await db.execute("update acct set balance = ?", (balance - 10,))
                await db.commit()

        await asyncio.gather(withdraw(), withdraw())
        async with aiosqlite.connect(path) as db, db.execute("select balance from acct") as cur:
            return int((await cur.fetchone())[0])

    noisy = cfg(latency=LatencyDist.uniform(0.0, 0.01, steps=5))
    outcomes = {simulate(main, seed=s, config=noisy).value for s in range(40)}
    assert outcomes == {80, 90}  # 90: one withdrawal was lost
    first = simulate(main, seed=3, config=noisy)
    again = simulate(main, seed=3, config=noisy)
    assert first.trace_hash == again.trace_hash


def test_a_crashed_process_loses_its_open_transaction(tmp_path: Path) -> None:
    path = fresh(tmp_path)

    async def main(sim: Sim) -> int:
        setup = await aiosqlite.connect(path)
        await setup.execute("create table t (v int)")
        await setup.commit()
        await setup.close()

        async def worker() -> None:
            db = await aiosqlite.connect(path)
            await db.execute("insert into t values (1)")  # implicit transaction, never committed
            await asyncio.sleep(10)

        proc = sim.process("worker", worker)
        await asyncio.sleep(1)
        proc.crash(mode="kill", restart=False)
        async with aiosqlite.connect(path) as db, db.execute("select count(*) from t") as cur:
            count = (await cur.fetchone())[0]
        return int(count)

    result = simulate(main, seed=0)
    assert result.ok, result.failure
    assert result.value == 0
    assert any(e["kind"] == "db.rollback_on_crash" for e in result.trace.events)


def test_aiosqlite_is_restored_after_the_run(tmp_path: Path) -> None:
    from aiosqlite.core import Connection

    before = Connection.__dict__["_execute"]
    simulate(lambda sim: asyncio.sleep(0), seed=0)
    assert Connection.__dict__["_execute"] is before
