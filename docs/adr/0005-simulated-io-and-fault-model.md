# ADR-0005: Simulated I/O, fault model and infrastructure (M2)

- **Status:** Accepted. The deviation from the brief was approved on 2026-12-05 under the human's standing delegation: deviations that do not hurt the core or the scope may be decided independently.
- **Date:** 2026-12-05

## Context

M2 adds simulated infrastructure (brief §5.6): ASGI workers, outbound HTTP, webhooks, a queue, a KV store and a SQL database, all with seeded faults and invariants. These components need one I/O model, so that ADR-0001 holds (nondeterminism only at I/O and timers) and so that crash points (§5.5) mean the same thing everywhere.

## Decision

### One I/O primitive

Every simulated operation (DB statement, KV call, queue call, HTTP request, webhook delivery) goes through `Sim.io(...)`:

1. **Request leg:** sleep for a latency chosen from the component's `LatencyDist`.
2. **Crash before effect:** if the caller is inside a process, it may crash here (`chance("<component>.crash_before_effect")`). The effect never happens.
3. **Effect:** the operation is applied atomically at this virtual instant, and durable state is marked dirty (this triggers invariant checks).
4. **Crash after effect, before response:** the process may crash here (`chance("<component>.crash_after_effect")`). The effect stays applied, but the caller never learns of it.
5. **Response lost** (network components only): the caller gets an error even though the effect was applied.
6. **Response leg:** sleep for another chosen latency, then return.

Choice kinds are `<component>.<name>.<decision>`, with index 0 benign (ADR-0004). Fault rates come from `faultbed.faults` configs and presets. A rate of 0 consumes no choice.

### Durable state and process resources

Durable stores belong to the `Sim`, not to processes, so they survive crashes. Per-process resources register crash hooks on the incarnation:

- open DB connections roll back and close;
- in-flight HTTP requests served by a dead worker fail on the client side with a connection error (after the response-leg latency);
- KV/queue leases simply expire.

### Database: SQLite on a temporary file in WAL mode (deviation from the brief)

The brief asks for in-memory SQLite. Measured on SQLite 3.45:

- With the in-memory `memdb` VFS, a *read* fails with "database is locked" while any other connection has an open write transaction. Real SQLite deployments (WAL mode) never do this, so it would report false positives.
- A temporary file in WAL mode (`synchronous=OFF`, deleted after the run) gives genuine SQLite semantics: readers see the last committed snapshot, and writers serialise with `SQLITE_BUSY`.
- The cost is about 42 µs per statement, against 4 µs with memdb. That's acceptable.

Each statement is one `Sim.io` call: an await point with latency. That is what exposes read-modify-write races. `SQLITE_BUSY` is retried in *virtual* time up to a configurable busy timeout (the real `timeout` is 0), modelling `busy_timeout`. Transactions follow SQLite semantics only. faultbed makes no Postgres isolation claims.

### HTTP

During a run, `httpx.AsyncHTTPTransport.handle_async_request` is patched to route through the simulation's `HttpRouter`. Every `httpx.AsyncClient` is covered, including clients created before the run and those built inside SDKs. Routes map a host to a simulated ASGI app (`sim.asgi(app, workers=N)`), an async handler, or (M4) a cassette. An unmatched request raises. Client timeouts in `request.extensions["timeout"]` are enforced in virtual time, raising `httpx.ReadTimeout` while the server keeps working: the classic "timeout, but the original also completed".

`sim.asgi(app, workers=N)` creates N processes. Each request goes to a worker chosen by `choose("asgi.<name>.worker", N)` and runs as a task in that worker's context, so a worker crash kills it. Passing an app *instance* means all workers share Python memory (documented). A zero-argument factory gives each incarnation a fresh app.

### Webhooks, queues, KV

- **Event source:** at-least-once delivery with exponential backoff in virtual time. Faults: duplicate, reorder (extra delay), delay, and drop-then-redeliver. A "fetch current object" endpoint (`GET https://<name>.provider.sim/objects/<id>`) lets correct handlers re-read the source of truth.
- **Queue:** messages become invisible on receive for a visibility timeout, and are redelivered if not acked. Faults: duplicate delivery and reorder.
- **KV:** get/set/delete/compare-and-set/set-if-absent with optional TTL, in virtual time.

### Invariants and quiescence

- `@sim.invariant` functions run after every loop iteration in which durable state changed or a side effect was recorded (or every iteration in paranoid mode).
- `sim.eventually(pred, within=...)` is checked at quiescence or at its deadline.
- `run_until_quiet(max_virtual_time)` waits until no infrastructure work is pending: no in-flight I/O, deliveries, visible or in-flight messages, or scheduled restarts. Exceeding the bound is a liveness failure.

## Alternatives considered

- **Patching `httpx.AsyncClient.__init__`** misses clients created before the run and custom transports. Patching the default transport's handler covers both.
- **Running ASGI requests in the client's task** (plain `httpx.ASGITransport`) makes worker crashes and server-side timeouts impossible to model. Rejected.
- **In-memory SQLite** was rejected because of the false lock errors above.

## Consequences

- Synchronous `httpx.Client` calls can reach synchronous fake handlers only. A synchronous call to a simulated ASGI app raises with guidance.
- The DB uses a temporary file (real local file I/O) per run, which is deterministic and cleaned up.
- Apps must reach the database through faultbed's async adapter (or, later, a shim for their driver). Unmodified apps that use a driver faultbed does not shim fail loudly when they open real sockets.
