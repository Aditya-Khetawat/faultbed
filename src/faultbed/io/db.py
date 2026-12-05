"""SimDB: SQLite with one simulated I/O operation per statement (brief §5.6, ADR-0005).

The database is a temporary SQLite file in WAL mode, so concurrency follows real SQLite:
readers see the last committed snapshot and writers serialise. ``SQLITE_BUSY`` is retried
in *virtual* time up to ``faults.db.busy_timeout`` (modelling ``busy_timeout``);
``SQLITE_BUSY_SNAPSHOT`` is raised at once, as SQLite does. Each statement is an await
point with latency, which is what exposes read-modify-write races. If the owning process
crashes, its open transactions roll back.

Application code uses the async DB-API-style adapter::

    conn = await sim.db.connect()
    async with conn.transaction():
        row = await conn.fetchone("select balance from accounts where id = ?", (1,))
        await conn.execute("update accounts set balance = ? where id = ?", (row[0] - 5, 1))

Invariants and test setup use the synchronous helpers (``count``, ``scalar``, ``rows``,
``executescript``), which are not simulated I/O.
"""

from __future__ import annotations

import asyncio
import atexit
import shutil
import sqlite3
import tempfile
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from faultbed.runtime.context import CURRENT_PROCESS

if TYPE_CHECKING:
    from faultbed.sim import Sim

Params = Sequence[Any] | dict[str, Any]


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, isolation_level=None, timeout=0, check_same_thread=True)
    conn.execute("pragma synchronous=off")
    conn.execute("pragma foreign_keys=on")
    return conn


class _DbFile:
    """One SQLite file per OS process, reset between runs, with a pool of idle connections.

    Creating a WAL database and opening connections costs tens of milliseconds per run
    (on Windows especially); statements themselves cost ~40 us. Reusing the file and the
    connections changes no semantics: ``reset()`` empties the database completely
    (SQLITE_DBCONFIG_RESET_DATABASE + VACUUM), and pooled connections are always returned
    rolled back, as a driver's pool would. ``check_determinism`` would expose any leak.
    """

    def __init__(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="faultbed-db-"))
        self.path = self.dir / "sim.sqlite"
        self.admin = _connect(self.path)
        self.admin.execute("pragma journal_mode=wal")
        self.idle: list[sqlite3.Connection] = []
        atexit.register(self.close)

    def reset(self) -> None:
        cookie = int(self.admin.execute("pragma schema_version").fetchone()[0])
        self.admin.setconfig(sqlite3.SQLITE_DBCONFIG_RESET_DATABASE, True)
        try:
            self.admin.execute("vacuum")
        finally:
            self.admin.setconfig(sqlite3.SQLITE_DBCONFIG_RESET_DATABASE, False)
        # Pooled connections cache the schema keyed by this cookie. The next run's DDL could
        # bring it back to a value they cached for a *different* schema, so move it past
        # every value used before: they all see a change and reload.
        self.admin.execute(f"pragma schema_version = {cookie + 1000}")
        for conn in self.idle:
            _scrub(conn)

    def acquire(self) -> sqlite3.Connection:
        return self.idle.pop() if self.idle else _connect(self.path)

    def release(self, conn: sqlite3.Connection) -> None:
        if conn.in_transaction:
            conn.rollback()
        self.idle.append(conn)

    def close(self) -> None:
        for conn in self.idle:
            conn.close()
        self.idle.clear()
        self.admin.close()
        shutil.rmtree(self.dir, ignore_errors=True)


_shared_file: _DbFile | None = None


def _db_file() -> _DbFile:
    global _shared_file
    if _shared_file is None:
        _shared_file = _DbFile()
    return _shared_file


def _scrub(conn: sqlite3.Connection) -> None:
    """Remove per-connection state a previous run may have left: temp objects, pragmas."""
    temp = conn.execute(
        "select type, name from temp.sqlite_master where type in ('table', 'view', 'trigger')"
    ).fetchall()
    for kind, name in temp:
        conn.execute(f'drop {kind} if exists temp."{name}"')
    conn.execute("pragma synchronous=off")
    conn.execute("pragma foreign_keys=on")


def _table_name(table: Any) -> str:
    name = table if isinstance(table, str) else getattr(table, "__tablename__", None)
    if not isinstance(name, str) or not name.replace("_", "").isalnum():
        raise ValueError(f"not a table name: {table!r}")
    return name


@dataclass
class Result:
    rows: list[tuple[Any, ...]]
    rowcount: int
    lastrowid: int | None

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.rows

    def scalar(self) -> Any:
        return self.rows[0][0] if self.rows else None


class SimDB:
    def __init__(self, sim: Sim) -> None:
        self._sim = sim
        self._file = _db_file()
        self._file.reset()
        self.path = self._file.path
        self._admin = self._file.admin
        self._connections = 0
        self._held: list[SimConnection] = []
        sim.on_cleanup(self._cleanup)

    def _cleanup(self) -> None:
        # Connections still held (by zombies, or never closed) go back to the pool.
        for conn in self._held:
            conn._release()
        self._held.clear()

    def _open_connection(self) -> sqlite3.Connection:
        return self._file.acquire()

    # -- synchronous helpers: setup and invariants (not simulated I/O) ----------------------

    def executescript(self, sql: str) -> None:
        """Create schema or seed data instantly (test setup)."""
        self._admin.executescript(sql)

    def rows(self, sql: str, params: Params = ()) -> list[tuple[Any, ...]]:
        """Read committed state instantly (for invariants)."""
        return self._admin.execute(sql, params).fetchall()

    def scalar(self, sql: str, params: Params = ()) -> Any:
        row = self._admin.execute(sql, params).fetchone()
        return None if row is None else row[0]

    def count(self, table: Any, **where: Any) -> int:
        """``select count(*) from table where k = v and ...`` on committed state."""
        name = _table_name(table)
        for column in where:
            _table_name(column)
        clause = " and ".join(f"{k} = ?" for k in where)
        sql = f"select count(*) from {name}" + (f" where {clause}" if clause else "")
        return int(self.scalar(sql, tuple(where.values())))

    # -- async adapter -----------------------------------------------------------------------

    async def connect(self) -> SimConnection:
        self._connections += 1
        name = f"db.conn{self._connections}"
        conn = await self._sim.io("db.connect", self._open_connection, self._sim.faults.db)
        sim_conn = SimConnection(self._sim, conn, name, self._file)
        self._held.append(sim_conn)
        return sim_conn


class SimConnection:
    def __init__(self, sim: Sim, conn: sqlite3.Connection, name: str, file: _DbFile) -> None:
        self._sim = sim
        self._conn: sqlite3.Connection | None = conn
        self._file = file
        self.name = name
        inc = CURRENT_PROCESS.get()
        if inc is not None:
            inc.on_crash.append(self._on_owner_crash)

    def _on_owner_crash(self) -> None:
        """The process died: its uncommitted work is lost, like a dropped SQLite connection."""
        if self._conn is not None and self._conn.in_transaction:
            self._sim.loop.record("db.rollback_on_crash", connection=self.name)
        self._release()

    def _release(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            self._file.release(conn)  # rolled back, back to the pool

    def _live(self) -> sqlite3.Connection:
        if self._conn is None:
            raise sqlite3.ProgrammingError(f"{self.name} is closed")
        return self._conn

    @property
    def in_transaction(self) -> bool:
        return self._conn is not None and self._conn.in_transaction

    async def _run(self, op: str, sql: str, params: Params = (), *, many: bool = False) -> Result:
        sim = self._sim
        faults = sim.faults.db
        waited = 0.0

        def effect() -> Result:
            conn = self._live()
            cur = conn.executemany(sql, params) if many else conn.execute(sql, params)
            rows = cur.fetchall() if cur.description else []
            return Result(rows, cur.rowcount, cur.lastrowid)

        while True:
            try:
                return await sim.io(f"db.{op}", effect, faults)
            except sqlite3.OperationalError as exc:
                busy = getattr(exc, "sqlite_errorname", "") == "SQLITE_BUSY"
                if not busy or waited >= faults.busy_timeout:
                    raise
                delay = sim.choices.latency("db.busy_retry", faults.busy_retry)
                sim.loop.record("db.busy_retry", connection=self.name, waited=waited)
                waited += delay
                await asyncio.sleep(delay)

    async def execute(self, sql: str, params: Params = ()) -> Result:
        return await self._run("execute", sql, params)

    async def executemany(self, sql: str, seq: Sequence[Params]) -> Result:
        return await self._run("execute", sql, seq, many=True)

    async def fetchone(self, sql: str, params: Params = ()) -> tuple[Any, ...] | None:
        return (await self.execute(sql, params)).fetchone()

    async def fetchall(self, sql: str, params: Params = ()) -> list[tuple[Any, ...]]:
        return (await self.execute(sql, params)).fetchall()

    async def scalar(self, sql: str, params: Params = ()) -> Any:
        return (await self.execute(sql, params)).scalar()

    async def begin(self, mode: str = "deferred") -> None:
        if mode not in ("deferred", "immediate", "exclusive"):
            raise ValueError(f"bad transaction mode {mode!r}")
        await self._run("begin", f"begin {mode}")

    async def commit(self) -> None:
        await self._run("commit", "commit")

    async def rollback(self) -> None:
        if self._conn is not None and self._conn.in_transaction:
            await self._run("rollback", "rollback")

    @asynccontextmanager
    async def transaction(self, mode: str = "deferred") -> AsyncIterator[SimConnection]:
        """``begin``; commit on success, roll back on error."""
        await self.begin(mode)
        try:
            yield self
        except BaseException:
            if self._conn is not None and self._conn.in_transaction:
                await self.rollback()
            raise
        await self.commit()

    async def close(self) -> None:
        self._release()
