"""Run aiosqlite inside a simulation (ADR-0009).

aiosqlite gives each connection a worker thread and sends every sqlite3 call to it. Threads
are refused in a simulation, so for the length of a run the shim runs those calls on the
loop thread instead. Each call is one simulated I/O operation, like a SimDB statement
(ADR-0005), with the ``faults.db`` latency and crash points. The file, locking and
isolation are real SQLite.

``SQLITE_BUSY`` is retried in *virtual* time, up to the busy timeout the application gave
``aiosqlite.connect(..., timeout=...)``. sqlite3 would otherwise sleep in real time inside
the call, and on the loop thread nothing could release the lock meanwhile.
``SQLITE_BUSY_SNAPSHOT`` is raised at once, as SQLite does. A process that crashes loses
its connections' uncommitted work.

Code using aiosqlite directly or through SQLAlchemy's ``sqlite+aiosqlite`` dialect runs
unchanged.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sqlite3
from functools import partial
from typing import TYPE_CHECKING, Any

from faultbed.runtime.context import CURRENT_PROCESS

if TYPE_CHECKING:
    from collections.abc import Callable

    from faultbed.sim import Sim


def available() -> bool:
    return importlib.util.find_spec("aiosqlite") is not None


class AiosqliteShim:
    """Replaces ``aiosqlite.Connection``'s thread hand-off with simulated I/O for a run."""

    def __init__(self, sim: Sim) -> None:
        self._sim = sim
        self._saved: dict[str, Any] = {}
        self._count = 0

    def install(self) -> None:
        from aiosqlite.core import Connection

        sim = self._sim
        shim = self

        def await_(conn: Any) -> Any:
            return conn._connect().__await__()  # no worker thread

        async def connect(conn: Any) -> Any:
            if conn._connection is None:
                raw: sqlite3.Connection = await sim.io(
                    "db.aiosqlite.connect", conn._connector, sim.faults.db
                )
                # The app's busy timeout becomes a virtual-time budget; sqlite3 must not
                # sleep in real time on the loop thread.
                busy_ms = raw.execute("pragma busy_timeout").fetchone()[0]
                raw.execute("pragma busy_timeout = 0")
                conn._faultbed_busy_timeout = busy_ms / 1000
                shim._count += 1
                conn._faultbed_name = f"aiosqlite-{shim._count}"
                conn._connection = raw
                owner = CURRENT_PROCESS.get()
                if owner is not None:
                    owner.on_crash.append(partial(shim._drop, conn))
            return conn

        async def execute(conn: Any, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
            if not conn._running or not conn._connection:
                raise ValueError("Connection closed")
            call = partial(fn, *args, **kwargs)
            budget = getattr(conn, "_faultbed_busy_timeout", 0.0)
            started = sim.now
            while True:
                try:
                    return await sim.io("db.aiosqlite", call, sim.faults.db)
                except sqlite3.OperationalError as exc:
                    waited = sim.now - started  # virtual time, retried statements included
                    if getattr(exc, "sqlite_errorname", "") != "SQLITE_BUSY" or waited >= budget:
                        raise
                    delay = sim.choices.latency("db.busy_retry", sim.faults.db.busy_retry)
                    sim.loop.record(
                        "db.busy_retry", connection=conn._faultbed_name, waited=round(waited, 6)
                    )
                    await asyncio.sleep(min(delay, budget - waited))

        def stop(conn: Any) -> None:
            conn._running = False
            raw, conn._connection = conn._connection, None
            if raw is not None:
                raw.close()

        for name, value in (
            ("__await__", await_),
            ("_connect", connect),
            ("_execute", execute),
            ("stop", stop),
        ):
            self._saved[name] = Connection.__dict__[name]
            setattr(Connection, name, value)

    def _drop(self, conn: Any) -> None:
        """The owning process died: its connection goes away with its open transaction."""
        raw, conn._connection = conn._connection, None
        conn._running = False
        if raw is not None:
            if raw.in_transaction:
                self._sim.loop.record("db.rollback_on_crash", connection=conn._faultbed_name)
            raw.close()  # an open transaction rolls back

    def uninstall(self) -> None:
        if not self._saved:
            return
        from aiosqlite.core import Connection

        for name, value in self._saved.items():
            setattr(Connection, name, value)
        self._saved.clear()
