# Limitations

faultbed makes an async Python program deterministic by controlling its event loop, its clocks and its sources of randomness. Anything outside that boundary is either refused loudly or listed here. If you find a source of nondeterminism that is not listed, `faultbed check-determinism` will usually show it: please report it.

## Not simulated (refused with `UnsupportedInSimulation`)

| What | What happens | What to do instead |
|---|---|---|
| Real sockets, DNS (`socket.connect`, `create_connection`, `getaddrinfo`, `loop.create_connection`, `sock_*`, ...) | raises | Route HTTP through the simulated ASGI app or the outbound HTTP router (M2) |
| OS threads (`threading.Thread.start`, `call_soon_threadsafe` from another thread) | raises | Use tasks |
| `loop.run_in_executor(<real executor>, ...)`, `set_default_executor` | raises | `run_in_executor(None, ...)` runs the function **inline**, which under-approximates thread-pool concurrency (for example FastAPI's synchronous endpoints) and is noted in the trace |
| Subprocesses, `os.system`, `os.fork`, pipes | raises | Fake the command |
| Signals, file-descriptor watching | raises | n/a |
| `time.sleep(> 0)` | raises | `await asyncio.sleep(...)` |

Real Postgres, Redis or multiple OS processes are out of scope for v0.1. The database will be SQLite with **SQLite semantics** (M2). faultbed does not claim Postgres isolation behaviour.

## Determinism caveats

- **Time captured before a run.** `time.time`, `datetime.now()` and friends are patched at C level by time-machine, so even `from time import time` is covered. `time.monotonic` and `time.perf_counter` are patched as module attributes (ADR-0002). A reference bound *before* the simulation starts (`from time import monotonic` at import time) keeps reading the real clock.
- **Local timezone on Windows.** On platforms without `time.tzset` (Windows), naive local times (`datetime.now()` without `tz`, `time.localtime()`) use the machine's timezone, so replays on machines in different zones can differ. Prefer timezone-aware UTC. On Linux and macOS the simulation runs with `TZ=UTC`.
- **Set iteration order of objects.** Sets of objects without a custom `__hash__` (for example the set returned by `asyncio.all_tasks()`) iterate in memory-address order, which can vary between runs. Even `asyncio.run()` cancels leftover tasks in this order. faultbed itself always uses creation order, but code under test that iterates such sets is a source of nondeterminism.
- **String hashing across processes.** With hash randomisation (`PYTHONHASHSEED` unset), sets and dict-like structures keyed by strings can iterate differently *in another process*. Within one process this is stable, and faultbed's own traces do not depend on it. Set `PYTHONHASHSEED` for cross-machine replays of programs that iterate string sets.
- **Random generators created before a run** and seeded from the OS keep their own state. Only the global `random`, unseeded `random.Random()` created during the run, `SystemRandom`, `secrets`, `os.urandom` and `uuid` are controlled.
- **Garbage collection** is paused during a run (collection timing would otherwise vary with allocation history). Long simulations that create reference cycles use more memory.
- **CPU time is free.** Code takes no virtual time between `await`s, so a slow computation is never interleaved with other tasks, just as with a real single-threaded loop, and CPU slowness is not modelled.

## Processes and crashes

- A process killed with kill -9 semantics never runs again. Its pending `finally` blocks run quietly *after* the simulation, against discarded state (ADR-0003).
- Processes must share state only through simulated durable stores (DB, KV, queues). Sharing Python objects between processes means a crash does not lose them, which is not realistic.
- Graceful shutdown and restart can overlap: the restart delay is counted from the crash, not from the end of cleanup.

## Python versions

faultbed supports CPython 3.12 and 3.13. Replay artifacts record the Python version, and replaying on a different minor version warns, because asyncio internals (and so traces) can differ between versions.
