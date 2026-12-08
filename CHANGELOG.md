# Changelog

## Unreleased

- The project's Homepage URL is now the website, https://aditya-khetawat.github.io/faultbed/. No code changes.

## 0.1.1 (2026-12-08)

**HTML failure report, redesigned**

- The page leads with what failed (the invariant or exception), the failure message and the replay command, with a copy button.
- Decisions are listed in the order they were made. Each links to its trace event and its point on the timeline.
- The timeline is drawn in event order rather than to scale in virtual time, so events at the same instant no longer pile up. It has a lane for decisions, gridlines where virtual time moves on, and a cursor at the failure. Events after the failure are faded. Long runs scroll sideways instead of being squeezed.
- Hovering over or tapping a point shows the event under the timeline; clicking it highlights the event in the table.
- The event table has every event. Task, clock and default-choice events are hidden behind a checkbox, and the filter applies to all of them.
- Light and dark colour schemes, usable on a phone. Still one self-contained file with no external resources, and the page reads without JavaScript.

## 0.1.0 (2026-12-08)

The first release.

**Runtime**

- `SimEventLoop` is an asyncio event loop with asyncio's FIFO ready queue, never reordered ([ADR-0001](docs/adr/0001-no-ready-queue-reordering.md)), and a virtual clock. It was checked against asyncio's own loop on 10,000 random programs.
- While a run is active, determinism patches are applied:
  - wall-clock and monotonic time follow the virtual clock;
  - `random`, `uuid`, `secrets`, `os.urandom` and `os.getpid` are seeded;
  - garbage collection is paused;
  - tasks and futures hash in creation order.
- Guards refuse sockets, threads, subprocesses and `time.sleep`. anyio worker threads and `run_in_executor` run inline.
- Simulated processes can crash (kill or graceful) and restart.
- Every run is a pure function of program, choices and configuration, and its trace hash is checked.

**Simulated infrastructure and faults**

- Multi-worker ASGI apps (FastAPI and Starlette, unmodified).
- Routed `httpx` and `httpx2` HTTP: external APIs and the OpenAI and Anthropic SDKs.
- Webhook event sources with duplicates, reordering, drops and retries.
- Queues with visibility timeouts.
- A key-value store.
- SQLite (SimDB) with a yield point per statement.
- aiosqlite, and so SQLAlchemy's async engine, as simulated I/O.
- Faults are seeded choices: latency, crash before or after an effect, lost responses and 5xx errors. Presets: `faults.none()`, `faults.webhooks()`, `faults.crashes()`.

**LLM and tool boundary**

- Cassettes record an agent's model calls and replay them offline in strict mode.
- `ScriptedModel` answers the OpenAI and Anthropic APIs from a plain function.
- `@faultbed.tool` records tool calls and their side effects.

**Search and developer experience**

- `@faultbed.sim_test` for pytest, with seed sweeps and Hypothesis search.
- A minimizer shrinks failures to the decisions that matter, and each shrunk failure is verified by replay.
- Replay artifacts (JSON) and an HTML report with a timeline.
- Invariants: `at_most_once`, `exactly_once`, `monotonic`, `converges_to`, and any function checked after every step.
- CLI: `faultbed run`, `replay`, `report`, `check-determinism` and `lint`.

**Evidence**

- Ten planted bugs, each with a fixed version.
- Benchmarks against a naive stress-test baseline (`docs/benchmarks.md`).
- A bug hunt in seven open-source projects, with every campaign logged in `bug-reports/LOG.md`, including those that found nothing.
