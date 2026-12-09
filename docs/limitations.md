# Limitations

faultbed makes an async Python program deterministic by controlling its event loop, its clocks and its sources of randomness. Anything outside that boundary is either refused loudly or listed here. If you find a source of nondeterminism that is not listed, `faultbed check-determinism` will usually show it: please report it.

## Not simulated (refused with `UnsupportedInSimulation`)

| What | What happens | What to do instead |
|---|---|---|
| Real sockets, DNS (`socket.connect`, `create_connection`, `getaddrinfo`, `loop.create_connection`, `sock_*`, ...) | raises | Route HTTP through the simulated ASGI app or the outbound HTTP router |
| OS threads (`threading.Thread.start`, `call_soon_threadsafe` from another thread) | raises | Use tasks |
| `loop.run_in_executor(<real executor>, ...)`, `set_default_executor` | raises | `run_in_executor(None, ...)` runs the function **inline**, which under-approximates thread-pool concurrency (for example FastAPI's synchronous endpoints) and is noted in the trace |
| anyio worker threads (`anyio.to_thread.run_sync`: Starlette/FastAPI sync endpoints, sync tools in agent frameworks) | run **inline** | Same under-approximation: two sync endpoints never overlap in a simulation |
| Subprocesses, `os.system`, `os.fork`, pipes | raises | Fake the command |
| Signals, file-descriptor watching | raises | n/a |
| `time.sleep(> 0)` | raises | `await asyncio.sleep(...)` |

Real Postgres, Redis or multiple OS processes are out of scope for v0.1.

## Simulated infrastructure

- **Database: SQLite semantics only.** `sim.db` is SQLite in WAL mode on a temporary file (ADR-0005): readers see the last committed snapshot, and writers serialise. `SQLITE_BUSY` is retried in virtual time up to `busy_timeout`, and `SQLITE_BUSY_SNAPSHOT` is raised immediately. faultbed does not claim Postgres isolation behaviour: a race that Postgres's `READ COMMITTED` would allow may show up differently, or not at all.
- **Databases: SimDB, or aiosqlite.** Use faultbed's async DB adapter (`await sim.db.connect()`), or aiosqlite directly or through SQLAlchemy's `sqlite+aiosqlite` dialect. Inside a simulation, aiosqlite's calls run on the loop thread as simulated I/O (ADR-0009). Other drivers (asyncpg, psycopg) open sockets and fail loudly. An application's own SQLite files persist between runs, so a harness must give each run a fresh copy.
- **ASGI app instances share Python memory across workers.** Pass a zero-argument factory (`sim.asgi(lambda: make_app(sim), workers=2)`) so that each worker incarnation gets its own app, as in a real deployment.
- **ASGI lifespan runs as in uvicorn** (`lifespan="auto"`): each worker incarnation runs the app's startup before it serves, and requests that reach it during startup wait rather than being refused. A graceful crash and the end of a run send shutdown; a kill does not. Pass `lifespan="on"` to require support or `"off"` to skip it.
- **Synchronous `httpx.Client`** cannot reach simulated services (they are async) and raises with guidance. Other HTTP libraries (aiohttp, requests) are not routed. aiohttp fails at the socket guard.
- **LLM SDKs:** only httpx-family clients (`httpx`, `httpx2`) are routed. The Anthropic SDK's optional aiohttp backend, and other HTTP libraries, hit the socket guard. A streamed (SSE) response served through the router arrives whole, after its total recorded latency. Use `CassetteTransport` with your own client to replay the chunk gaps.
- **Scripted models test how an agent handles model behaviour**, not model quality: the policy decides what the "model" says.
- **Webhook and queue fault models are generic**, not models of any specific vendor.
- **Quiescence is infrastructure-level.** `run_until_quiet()` knows about in-flight I/O, deliveries, queue messages, server work and process restarts, but not about application work that a polling loop will pick up later. Use `sim.wait_until(predicate, timeout=...)` for that.

## Determinism caveats

- **Time captured before a run.** `time.time`, `datetime.now()` and friends are patched at C level by time-machine, so even `from time import time` is covered. `time.monotonic` and `time.perf_counter` are patched as module attributes (ADR-0002). A reference bound *before* the simulation starts (`from time import monotonic` at import time) keeps reading the real clock.
- **Local timezone on Windows.** On platforms without `time.tzset` (Windows), naive local times (`datetime.now()` without `tz`, `time.localtime()`) use the machine's timezone, so replays on machines in different zones can differ. Prefer timezone-aware UTC. On Linux and macOS the simulation runs with `TZ=UTC`.
- **Set iteration order of objects.** Tasks and futures created in a simulation (by `create_task`, `ensure_future`, `loop.create_future`, eager task factories, anyio and so on) hash by their creation number on the loop (ADR-0008). So a set of them, the background-task set the asyncio docs recommend, `asyncio.wait`'s `done`/`pending`, or `asyncio.all_tasks()`, iterates in the same order on every run. Other objects without a custom `__hash__` still hash by memory address: user objects, and a future constructed as `asyncio.Future()` directly. A set of those iterates in an order that can vary between runs, as can tasks made by a custom task factory that builds plain `asyncio.Task`s. faultbed itself always uses creation order.
- **String hashing across processes.** With hash randomisation (`PYTHONHASHSEED` unset), sets and dict-like structures keyed by strings can iterate differently *in another process*. Within one process this is stable, and faultbed's own traces do not depend on it. Set `PYTHONHASHSEED` for cross-machine replays of programs that iterate string sets.
- **Random generators created before a run** and seeded from the OS keep their own state. Only the global `random`, unseeded `random.Random()` created during the run, `SystemRandom`, `secrets`, `os.urandom` and `uuid` are controlled.
- **Garbage collection** is paused during a run (collection timing would otherwise vary with allocation history). Long simulations that create reference cycles use more memory.
- **CPU time is free.** Code takes no virtual time between `await`s, so a slow computation is never interleaved with other tasks, just as with a real single-threaded loop, and CPU slowness is not modelled.

## Performance

- **Many tasks waking at different instants.** After every loop step the loop checks each live task for completion, so a run costs roughly steps × live tasks. Typical tests (tens of tasks) and many tasks waking together stay linear: 4,000 tasks with 80,000 sleeps over 13 distinct wake times take 0.9 s. When every task wakes at its own instant it grows quadratically: 1,000 tasks with 20,000 sleeps take 3.3 s, 2,000 take 14 s (measured 2026-12-09, Windows, Python 3.12). A fix has to keep `task.finish` events in the same trace order; see [ideas.md](ideas.md).

## Processes and crashes

- A process killed with kill -9 semantics never runs again. Its pending `finally` blocks run quietly *after* the simulation, against discarded state (ADR-0003).
- Processes must share state only through simulated durable stores (DB, KV, queues). Sharing Python objects between processes means a crash does not lose them, which is not realistic.
- Graceful shutdown and restart can overlap: the restart delay is counted from the crash, not from the end of cleanup.

## Python versions

faultbed supports CPython 3.12 and 3.13. Replay artifacts record the Python version, and replaying on a different minor version warns, because asyncio internals (and so traces) can differ between versions.
