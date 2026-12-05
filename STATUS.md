# Status

## Current milestone: M2 (simulated infrastructure): acceptance checks met

### Session 2026-12-05 (M2)

**Done**
- ADR-0005, the simulated I/O and fault model. Every operation goes through `Sim.io`: latency, crash before the effect, the atomic effect, crash after the effect, response lost, response latency. Fault configs and presets are in `faultbed.faults` and are stored in the replay artifact config.
- Components in `src/faultbed/io/`:
  - `sim.asgi(app_or_factory, workers=N)`: in-process ASGI through `httpx.ASGITransport`; each request goes to a chosen worker process. A worker crash fails its in-flight requests; dead workers refuse connections.
  - Outbound HTTP router: patches `httpx`'s default transports for the run, so every `AsyncClient` is routed, including clients inside SDKs. It enforces client timeouts in virtual time while the server keeps working, and injects 503s and lost responses. An unrouted request fails the run.
  - `sim.event_source`: at-least-once webhooks with backoff; independent (possibly overlapping) duplicates, reorder, delay and drop; and a "fetch current object" provider API.
  - `sim.queue` (visibility timeout, ack, stale receipts, duplicate, reorder) and `sim.kv` (CAS, set-if-absent, TTL, incr).
  - `sim.db`: SQLite, one I/O operation per statement, BUSY retried in virtual time, rollback of open transactions on crash.
- **Deviation from the brief, recorded in ADR-0005:** the DB is SQLite on a temporary file in **WAL** mode, not in-memory. In-memory (`memdb`) SQLite raises "database is locked" for *readers* while any write transaction is open, which real deployments never do and which would cause false positives. WAL is about 42 µs per statement against 4 µs.
- Invariants: `@sim.invariant`, run after every step that changed durable state; the helpers `at_most_once`, `exactly_once`, `monotonic` and `converges_to`; `sim.eventually`, `sim.run_until_quiet(max_virtual_time)`, `sim.wait_until`; failures of kind `invariant`/`liveness` that name the check. `faultbed.sweep()` runs a seed sweep.
- **Planted bugs 1–7** in `examples/planted_bugs/`, each with `buggy.py`, `fixed.py`, `scenario.py` and a README; FastAPI apps on SimDB, plus a fake payment provider that honours `Idempotency-Key`.
- Framework bugs found and fixed along the way, each with a regression test:
  - **Kill took effect only at the next loop batch.** A process killed mid-batch could still run callbacks already queued in that batch. This was found by the full-budget false-positive check: the "fixed" outbox failed at seed 380.
  - I/O in flight in a killed process leaked its pending counter, so the run never became quiet. Counts are now drained per incarnation on crash.
  - Server-side work was not counted toward quiescence.
  - `shutdown_asyncgens` tried to close generators frozen in zombie tasks.
  - Creating an `httpx` client in a run built a real SSL context (about 0.2 s each). Transports created during a run now skip their connection pool, which made one scenario's sweep 7.6× faster.
- Security hardening (an automated review finding on M1): `faultbed replay` only loads artifact-named targets inside the project, and replays always run with guards on.
- Tests: **178 pass** on Python 3.12 (170 fast, 7 slow full-budget false-positive checks, 1 perf), plus the 10,000-program fuzz in the slow job. ruff and `mypy --strict` (core/runtime) pass. CI now has a separate `slow` job.

**M2 acceptance: planted bugs 1–7 are found by a seed sweep, and every fixed version passes** (measured locally, Windows, Python 3.12; find budget 200 seeds, full budget 500 seeds)

| # | Bug | Runs to first failure | Wall time | Failure (virtual time) | Fixed: 500 seeds |
|---|---|---|---|---|---|
| 1 | `double_charge_duplicate_webhook` | 8 | 0.55 s | invariant `at_most_one_charge` at t=0.17 s | pass (24 s) |
| 2 | `out_of_order_subscription` | 5 | 0.28 s | invariant `subscription_status_matches_provider` at t=13.22 s | pass (32 s) |
| 3 | `lost_update_counter` | 1 | 0.06 s | `AssertionError` (final balance) at t=0.26 s | pass (31 s) |
| 4 | `oversell_inventory` | 1 | 0.05 s | invariant `never_oversold` at t=0.14 s | pass (27 s) |
| 5 | `retry_without_idempotency_key` | 1 | < 0.01 s | invariant `at_most_once(charge:order-1)` at t=3.70 s | pass (1 s) |
| 6 | `crash_after_external_call` | 1 | 0.08 s | invariant `at_most_once(charge:order-2)` at t=11.82 s | pass (23 s) |
| 7 | `missing_outbox` | 3 | 0.12 s | invariant `no_email_without_a_user` at t=2.30 s | pass (29 s) |

Honest caveats. These bugs and scenarios were written by the same author as the tool, and each scenario is built to provoke its bug: several fail on the very first seed. That shows the fault models can express these bugs. It says little yet about finding unknown bugs, which is what M5 is for. The naive-baseline comparison (brief §8) comes in M6. Every found failure replays exactly (`test_found_failure_replays_exactly`).

**Known gaps**
- No shims yet for real DB drivers (asyncpg, aiosqlite, SQLAlchemy). Apps must use `sim.db.connect()`. The brief's SQLAlchemy integration is still to do (sync engine first; async is a stretch).
- ASGI lifespan events are not run.
- The planted scenarios use `sweep` (seeds). Hypothesis search, shrinking, the pytest plugin, the HTML report and lint are M3.
- A run takes about 50–70 ms with the DB and ASGI (temporary SQLite file, FastAPI startup per incarnation). Performance work is M6.

**Next: M3** (search, shrinking, DX): Hypothesis-driven search with shrink-and-verify, `@faultbed.sim_test` pytest plugin, typer CLI (`run`, `replay`, `check-determinism`, `lint`, `report`), HTML failure report, AST lint. Done when the median shrink cuts the choice count by ≥90% on planted bugs, every saved artifact replays, and a new user can follow the quickstart in under ten minutes (needs the human).

**Open questions for the human**
- Is the DB deviation (temporary-file WAL instead of in-memory, ADR-0005) acceptable?

## M1 (deterministic runtime core): acceptance checks met

### Session 2026-12-05 (M1)

**Done**
- `ChoiceSource` in `core/choices.py`: `SeededChoices`, `HypothesisChoices` and `ReplayChoices`, with `LatencyDist` (discrete) and `chance()`. Index 0 is always the benign option (ADR-0004). Every choice is recorded and traced; replay checks the kind and n at each step.
- Replay artifact in `core/artifact.py`: the JSON stores the choice table, versions, config, the expected trace hash and the failure.
- Determinism patches in `runtime/patches.py`, with ADR-0002: time-machine for wall-clock time (C level, so captured imports are covered); faultbed's own `monotonic`/`perf_counter`; seeded `random`, unseeded `Random()`, `os.urandom`, `SystemRandom`/`secrets`, `uuid1`/`uuid4`, `os.getpid`; GC paused. Everything is restored exactly.
- Forbidden-API guards: sockets, DNS, threads, subprocess, `os.system`, `os.fork` and `time.sleep` raise `UnsupportedInSimulation` with guidance.
- Processes with crash and restart in `runtime/process.py`, with ADR-0003. Ownership goes through a context variable. Kill drops all callbacks of the dead incarnation (no cleanup runs). Graceful cancels its tasks. Restart comes after a chosen delay, with a new pid. `crash_current_process()` provides crash points.
- `Sim` facade in `sim.py`: `simulate`, `replay`, `check_determinism`, `SimResult.to_artifact`. The `faultbed` CLI has `run`, `replay` and `check-determinism` (argparse for now; typer in M3).
- `SimEventLoop` fidelity fixes, found by the new differential tests:
  - A traceback cycle through the loop's frame kept finished tasks alive, so "exception never retrieved" was reported late.
  - Task tracking now uses weak references, so tracing never extends a task's lifetime.
- Tests: **119 pass** on Python 3.12, including 1 slow test (the 10,000-program fuzz, about 25 s). They cover:
  - **asyncio conformance (brief §6):** 17 scenarios. Each runs on `SimEventLoop` *and* on asyncio's own `SelectorEventLoop` driven by a virtual-clock selector, and the timestamped logs must be identical.
  - **Differential fuzzing:** 500 random programs in the default suite and **10,000** in the slow suite; all logs are identical to real asyncio's.
  - Patches, guards, processes, choices (including Hypothesis shrinking a full `Sim` run and exact replay of the shrunk run), artifacts and the CLI.
- Docs: `docs/concepts.md`, `docs/limitations.md`, ADR-0002/0003/0004; README "What works today" (its snippet was verified by running it).

**M1 acceptance**

| Criterion | Result |
|---|---|
| All asyncio conformance tests in §6 pass | 17/17, each checked against asyncio's own loop; plus 10,000 random programs with identical logs |
| `check-determinism` gives 10,000 identical hashes on the examples | toy: 10,000 runs, 1 hash (11.9 s); crashy_worker: 10,000 runs × 5 seeds, 1 hash each (11–13 s per seed); identical across processes with `PYTHONHASHSEED` 0/1/999 |
| Replaying from the choice sequence reproduces the trace exactly | yes: tests compare full trace lines, including the Hypothesis-shrunk run, and every `check-determinism` replays its first run |
| Using a forbidden API raises a clear error | yes: 7 guard tests plus 29 loop methods; inside a `Sim` the failure is reported as `UnsupportedInSimulation` with a fix hint |

**Things learned (recorded in docs/limitations.md)**
- `asyncio.all_tasks()` returns a set ordered by memory address. Even `asyncio.run()` cancels leftover tasks in that order, which is nondeterministic on real asyncio. faultbed's own teardown uses creation order.
- `random.Random()` with no seed reads OS entropy at C level, not through `os.urandom`, so it needed its own patch.
- Python 3.11+ keeps a traceback's caller frames alive (`f_back` is materialised when the frame exits). Any helper that runs callbacks must drop its references before returning, as asyncio's `Handle._run` does.

- Test-harness bug, now fixed: the reference loop (asyncio's `SelectorEventLoop`) builds a self-pipe with `socket.socketpair()`, which on Windows is a real localhost TCP connection. 10,000 loops exhausted ephemeral ports, and `accept()` hung intermittently. The reference loop now has no self-pipe. faultbed itself uses no sockets.

**Known gaps**
- The per-step `task.finish` scan is O(live tasks). Revisit if M2 apps have thousands of tasks.
- Graceful-crash cleanup can overlap a quick restart (the delay is counted from the crash).
- The CLI is argparse. The brief's typer `cli` extra comes in M3 with `lint` and `report`.

**Next: M2** (simulated infrastructure): ASGI in-process with N workers, the outbound HTTP router, the event source (webhooks), queue, KV, SimDB (SQLite) with yield points, the fault engine and invariants. Done when planted bugs 1–7 are found by a seed sweep and every `fixed/` version passes. `httpx` will be added as a dependency then (allowed by the brief).

**Open questions for the human**
- None right now.
