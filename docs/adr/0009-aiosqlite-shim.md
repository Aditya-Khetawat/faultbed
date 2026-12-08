# ADR-0009: aiosqlite runs as simulated I/O on the loop thread

- **Status:** Accepted (a decision taken under the delegation of 2026-12-05: it widens what can be tested and adds no runtime dependency)
- **Date:** 2026-12-08

## Context

The M5 stretch target, lnbits, keeps its data in SQLite through SQLAlchemy's `sqlite+aiosqlite` dialect, like many FastAPI services. aiosqlite gives each connection a worker thread and sends every `sqlite3` call to it, so inside a simulation the thread guard refused it. `limitations.md` listed this ("drivers are not shimmed yet").

## Decision

When aiosqlite is installed, the simulation patches `aiosqlite.core.Connection` for the run, and restores it afterwards:

- **Calls run on the loop thread.** `__await__`, `_connect`, `_execute` and `stop` no longer use the worker thread. Every call aiosqlite would have sent to it (connect, execute, fetch, commit, close…) is one `sim.io` operation. It has `faults.db` latency and crash points, as a SimDB statement does (ADR-0005). The file, locking and isolation are real SQLite.
- **`SQLITE_BUSY` is retried in virtual time.** It is retried up to the busy timeout the application itself configured (`aiosqlite.connect(..., timeout=...)`, sqlite3's default 5 s). That timeout is read from the connection and then set to 0, because sqlite3 would otherwise sleep in real time inside the call. On the loop thread, nothing could release the lock meanwhile. `SQLITE_BUSY_SNAPSHOT` and other errors are raised at once.
- **Crashes.** A connection opened in a simulated process is closed when that process crashes, so its open transaction rolls back.

## Consequences

- Code that uses aiosqlite directly, or through SQLAlchemy's async engine, runs unchanged. lnbits' payment services run deterministically, at about 0.25 s of real time per run.
- aiosqlite is a dev dependency, used for the tests (`tests/io/test_aiosqlite_shim.py`). It is not a runtime dependency: the shim does nothing when it is not installed.
- Applications keep their own database files, and a harness must give each run a fresh one (for example, copy a migrated template).
- Not covered: asyncpg and other drivers that open sockets still hit the socket guard. `Connection.iterdump()` and other aiosqlite helpers built on their own threads are untested.
