# Status

## Current milestone: M5 (bug hunting in real code): IN PROGRESS, all six shortlisted repos and the lnbits stretch target hunted (2026-12-08)

**Outcome so far.** 7 repositories hunted. 3 draft reports written (one of them private), **0 submitted, 0 confirmed by maintainers**. 1 known bug rediscovered. Details per repository, including the campaigns that found nothing, are in `bug-reports/LOG.md`.

| Repository | Version | Campaign | Result |
|---|---|---|---|
| openai-agents-python | 0.26.2 | 3,000 seeds + 3 searches | nothing found |
| langgraph | 1.2.25 | fan-out 2,000 + 2 searches; agent 1,500 + 2 searches | nothing found |
| pydantic-ai-slim | 2.79.0 | 3,000 seeds + 3 searches | nothing found |
| procrastinate | 3.12.0 | 150 seeds; then 3,000 + 3 searches with the fix applied | **draft** `procrastinate-1.md`: a one-shot worker with `concurrency > 1` leaves lock-sharing jobs in `todo` |
| taskiq | 0.13.0 | 150 seeds; then 3,000 + 3 searches with the fix applied | **draft** `taskiq-1.md`: `InMemoryBroker.wait_all()` returns while retries still run. Open PR taskiq#643 would fix it, so the draft is a comment for that PR |
| faststream | 0.7.9 and `main` | 0.7.9: 300 seeds; `main`: 3,000 + 3 searches | known bug faststream#3366 (fixed on `main`, unreleased) rediscovered on 0.7.9; nothing new on `main` |
| lnbits | 1.7.1 | 300 seeds; then 2,000 + 3 searches with the fix applied | **draft, private**: 1 finding, kept out of this repository until disclosed (see below) |

All three drafts have a plain-asyncio reproduction (no faultbed needed), a verified suggested fix, and a shrunk replay artifact in `bug-reports/artifacts/`. All three artifacts replay exactly from the CLI and across repeated in-process runs.

**Open for the human**
- Review the drafts and submit them if they hold up. **I do not post anything.** `procrastinate-1.md` would be a new issue. `taskiq-1.md` suggests a comment on the open PR taskiq#643 rather than a new issue.
- procrastinate-1 is unchecked on real PostgreSQL: none is available here. An untested Postgres reproduction is included. The in-memory connector emulates the fetch SQL, and the report says so.
- **lnbits-1 is to be reported privately**, through GitHub's private vulnerability reporting for lnbits/lnbits, as its `SECURITY.md` asks. Not as an issue or PR. The draft (`bug-reports/lnbits-1.md`), its reproduction, the harness (`hunts/lnbits/`) and its artifact are in the local working copy only: `.git/info/exclude` keeps them out of commits. Once lnbits has fixed it, or said it is not a security issue, they can be committed and the LOG row filled in.
- Next: M6 (benchmarks, docs, release).

**faultbed changes driven by the hunts**
- `httpx2` routing, and anyio worker threads run inline (ADR-0007 and commit `165ac70`), so the OpenAI/Anthropic SDKs and pydantic-ai run unmodified.
- Eager tasks (`asyncio.eager_task_factory`, used by LangGraph) are named, owned and killed with their process.
- **Tasks and futures hash by creation number (ADR-0008).** taskiq iterates a set of tasks, and a saved artifact stopped replaying once the allocator shifted (2 of 8 in-process replays matched). Fixed; `tests/runtime/test_set_order.py` churns the allocator between runs.
- **CLI file targets keep their module name (ADR-0008).** procrastinate and taskiq put `__module__` into task names that reach the trace, so the CLI's old `_faultbed_target_<stem>` name changed the hash.

- **aiosqlite runs inside simulations (ADR-0009).** Calls run on the loop thread as `sim.io("db.aiosqlite", ...)`. `SQLITE_BUSY` is retried in virtual time up to the app's own busy timeout, and a crashed process's connections roll back. aiosqlite is a dev dependency only; the shim installs itself when aiosqlite is importable.

**Decisions closed (2026-12-08)**, under the human's delegation:
- Both ADR-0008 decisions above. They strengthen determinism and narrow no scope.
- Harnesses take `FAULTBED_PATCH_KNOWN=1` to apply the drafted fix, so a campaign can look for other bugs without the known one masking them.
- The aiosqlite shim (ADR-0009). It widens what faultbed can run and adds no runtime dependency.
- lnbits material is kept local, because its `SECURITY.md` asks for private disclosure and this repository is public.
- faststream is hunted on `main` rather than 0.7.9, because 0.7.9's known bug is already fixed there. The harness is kept able to catch it on 0.7.9 as a check that it works (72 of 300 runs).

**Lessons from triage**
- My first procrastinate fix sketch was incomplete: 17 of 3,000 patched runs still failed, through a lock holder finishing while the final fetch was in flight. A patched campaign is what caught it. The draft now carries the tightened fix, which has 0 failures in 3,017 runs.
- A check can pass vacuously. One lnbits check first passed for a reason unrelated to the code under test; make each check fail on purpose before trusting a clean campaign.
- Search for duplicates before drafting. The faststream finding was a duplicate, and the taskiq one overlaps an open PR.

## M4 (LLM and tool boundary): acceptance checks met

### Session 2026-12-06 (M4)

**Done**
- **Real SDKs run unmodified inside simulations.** Probing showed that `openai` 3.65 and `anthropic` 2.17 build their default clients on `httpx2` (Pydantic's httpx fork), which faultbed's router did not patch: an SDK call hit the DNS guard (it failed loudly, as designed). The router (and recording) now patch every httpx-family transport and convert at the boundary. Both SDKs work with no custom `http_client`, including retries, and runs stay deterministic.
- `faultbed.llm.Cassette` (strict, replay with a fallback, and record via `recording()`). Matching uses method + URL + canonical JSON body (volatile fields removed) + occurrence index. Responses replay after their recorded latency in virtual time. Only `content-type` headers are kept. `CassetteTransport` streams SSE chunks with their recorded gaps.
- `ScriptedModel`: speaks the OpenAI Chat Completions and Anthropic Messages APIs (streaming and not) from a policy function. Tool-call ids depend only on the conversation (stable across resume). `req.choose()` expresses model nondeterminism as simulated choices.
- `@faultbed.tool(effect=...)`: tool calls and side effects in `sim.tool_calls` and the trace, so `at_most_once` works on tools.
- `examples/agent_refunds`: a checkpointing refund agent (plain OpenAI SDK, no faultbed imports), a committed cassette, a recorder (offline from the policy, or `--live` against any OpenAI-compatible endpoint, such as Ollama), and replay plus exploration scenarios.
- **Planted bugs 8–10** (agent tool re-executed on resume; lock leaked on cancellation; work outliving the visibility timeout). The planted suite now covers all ten of the brief's bugs. Every one is found, and every fixed version passes 500 seeds in the slow suite.
- **Minimizer** after a time-boxed Hypothesis shrink (ADR-0007): decisions addressed as `(kind, occurrence)`, singles, then ddmin, then value lowering, all verified by strict replay. It fixed slow, poor shrinks on long runs: `lock_leak_on_cancel` went from 250 to 170 decisions in 44 s, to **250 to 1 in 10 s**.
- ADR-0007. Docs updated (concepts, limitations, README).

**M4 acceptance**

| Criterion | Result |
|---|---|
| An example agent (plain SDK loop) replays offline with an identical trace hash | **Yes:** `examples/agent_refunds`, strict cassette replay, **100 runs, 1 trace hash**, the same answers as recorded (`tests/examples/test_agent_refunds.py`). A LangGraph example was not attempted (the brief says "if feasible"). The plain SDK loop is the core requirement. |
| Planted bug 8 is found with `ScriptedModel` | **Yes:** found in 5 seed-sweep runs (0.8 s) and by search. Shrunk 55 -> **1** decision: `http.refunds.sim.crash_after_effect` (the agent died right after the refund took effect). |
| CI runs with no API key | **Yes:** no test needs a key or the network. The cassette was recorded from the scripted policy. |

**M3 shrink criterion, re-measured with the minimizer:** median decision reduction **96.1%** (target 90%; it was 88.9%). `bench/results/shrink.json`:

| Bug | Decisions | Shrunk to | Search wall time |
|---|---|---|---|
| `agent_tool_reexecuted_on_resume` | 55 -> 1 | http.refunds.sim.crash_after_effect=850/1000 | 4.8 s |
| `crash_after_external_call` | 31 -> 1 | http.payments.sim.crash_after_effect=900/1000 | 0.8 s |
| `double_charge_duplicate_webhook` | 22 -> 1 | webhooks.stripe.duplicate=500/1000 | 5.1 s |
| `lock_leak_on_cancel` | 250 -> 1 | report.work=9/16 | 10.2 s |
| `lost_update_counter` | 0 -> 0 | (none needed) | 0.1 s |
| `missing_outbox` | 28 -> 7 | http.api.sim.latency=25/50, http.api.sim.latency=43/50, db.begin.latency=33/50, db.connect.latency=29/50, db.execute.latency=21/50, db.begin.latency=12/50, db.begin.crash_before_effect=920/1000 | 11.2 s |
| `out_of_order_subscription` | 20 -> 2 | webhooks.billing.reorder=600/1000, webhooks.billing.reorder_delay=2/60 | 1.2 s |
| `oversell_inventory` | 0 -> 0 | (none needed) | 0.1 s |
| `queue_visibility_timeout_double_work` | 92 -> 1 | invoice.render=30/50 | 3.5 s |
| `retry_without_idempotency_key` | 5 -> 1 | payments.processing=19/40 | 0.1 s |

`missing_outbox` stops at 7. With Hypothesis's shrink time-boxed, the 1-decision version (a crash at commit) is not among the decisions the minimizer starts from. An unbounded Hypothesis shrink found it earlier, at a much higher cost. This trade-off is documented rather than tuned away.

**Known gaps**
- Only httpx-family clients are routed (the Anthropic SDK's optional aiohttp backend is not).
- No LangGraph example yet.
- Through the router, a streamed response arrives whole after its total recorded latency (`CassetteTransport` keeps the per-chunk gaps).

**Next: M5** (bug hunting in real code): choose 5–10 active open-source repositories with async webhooks, billing, queues or agent tool execution; write harnesses; triage every finding by hand; draft reports in `bug-reports/` for you to review and submit (nothing is posted by me); keep `bug-reports/LOG.md` honest, including repositories where nothing was found.

**Open questions for the human**
- None right now. M5 involves choosing target repositories; I will propose a shortlist with reasons before writing harnesses.

## M3 (search, shrinking, developer experience): done (shrink target since met in M4: 96.1%)

### Session 2026-12-05 (M3)

**Done**
- ADR-0006 (search, failure signatures, shrink metric, dependency-free tooling).
- `faultbed.search()`: Hypothesis drives every choice; each failure signature gets its own exception class, so shrinking never wanders to a different bug; the smallest run is **verified by replay** (same signature, same trace hash) before it is saved as `.faultbed/failures/<test>-<hash>.json` plus `.html`. Hypothesis overruns (more choices than its per-example budget) are discarded cleanly instead of leaking `StopTest` into asyncio tasks.
- `@faultbed.sim_test` plus a pytest plugin (the `pytest11` entry point): Hypothesis search by default, `seeds=N` for a plain sweep; fixtures after `sim`; options `--faultbed-examples`, `--faultbed-derandomize` (the default when `$CI` is set), `--faultbed-dir`, `--faultbed-no-save`, `--faultbed-replay`.
- HTML report (standard library only): summary, decisions, an SVG timeline lane per process or component, a filterable event log. The trace now records `io.effect` for every simulated operation and `http.request` for HTTP, so the race is visible in the report.
- CLI: `run`, `replay`, `report`, `check-determinism`, `lint`. Replaying a `@sim_test` artifact loads the test's async body.
- Lint: FB001–FB010 (the brief's list, plus `from time import monotonic` and iterating `asyncio.all_tasks()`), `--json`, and `# faultbed: ignore[...]`. faultbed's own sources and examples lint clean.
- **A working quickstart** (`examples/quickstart/`, README "Quickstart"): an unmodified FastAPI webhook handler, a `@sim_test`, the real failure output, replay, report, fix and pass. Checked end to end locally.
- Performance: a DB+ASGI run went from 54 ms to **14 ms**, using one SQLite file per OS process reset between runs and pooled connections (scrubbed, with the schema cookie bumped). A regression test, plus `check_determinism`, guards against state leaking between runs; one such leak (a stale cached schema) was found and fixed before commit.
- Deviations from the brief, recorded in ADR-0006: no typer/jinja2 extras (argparse CLI, standard-library HTML), so the full tool needs no extra installs.

**M3 acceptance**

| Criterion | Result |
|---|---|
| Median shrink reduces the choice count by at least 90% on planted bugs | **Missed narrowly: 88.9%** median reduction in *decisions* (non-default choices) over the 5 bugs whose first failure had any. The raw choice count barely changes (median 4.8%), because the program's structure fixes it (every statement draws a latency). 2 bugs (lost update, oversell) fail on the all-default schedule, so there is nothing to shrink. Per bug below; raw data in `bench/results/shrink.json`. |
| Every saved artifact replays to the same failure | **Yes**: 7/7 verified by replay; also tested via the CLI and `pytest --faultbed-replay`. |
| A new user can follow the quickstart in under ten minutes | **2 min 15 s** from an empty folder (67 s of it `pip install` from GitHub): fresh virtualenv, files fetched from the README links, failing run (shrunk to 1 decision), `faultbed replay`, `faultbed report`, fix, passing run. Caveat: run by me, the author, not a newcomer, at the human's request. It turned up three snags, all fixed: stale `faultbed --help` text, no note that the sample output varies between runs, and a fix that had to be re-indented by hand (now a ready-to-paste block in the README, verified by test). |

Shrink results (derandomized search, max 300 examples; Windows, Python 3.12):

| Bug | First failure | Decisions | Reduction | Choices | Search wall time | Artifact replays |
|---|---|---|---|---|---|---|
| `crash_after_external_call` | example 3 (0.62 s) | 29 → 1 | 96.6% | 30 → 23 | 2.06 s | yes |
| `double_charge_duplicate_webhook` | example 7 (0.28 s) | 20 → 4 | 80.0% | 21 → 20 | 7.42 s | yes |
| `lost_update_counter` | example 1 (0.04 s) | 0 → 0 | n/a (0 at first failure) | 28 → 28 | 0.09 s | yes |
| `missing_outbox` | example 51 (0.82 s) | 32 → 1 | 96.9% | 41 → 35 | 2.66 s | yes |
| `out_of_order_subscription` | example 19 (0.25 s) | 18 → 2 | 88.9% | 20 → 20 | 1.64 s | yes |
| `oversell_inventory` | example 1 (0.02 s) | 0 → 0 | n/a (0 at first failure) | 25 → 25 | 0.06 s | yes |
| `retry_without_idempotency_key` | example 3 (0.01 s) | 7 → 1 | 85.7% | 7 → 5 | 0.08 s | yes |

The shrunk failures read as the bugs' causes. For example, `crash_after_external_call` shrinks to the single decision `http.payments.sim.crash_after_effect`, and `missing_outbox` to `db.execute.crash_before_effect`.

**Known gaps**
- The 90% shrink target is missed by about 1 point. The remaining decisions look necessary (for example, the duplicate-webhook race needs the duplicate plus timing that makes the copies overlap), so I have not tuned the planted scenarios to hit the number.
- Hypothesis's per-example choice budget limits very long scenarios (overruns are discarded). Bound virtual time in long tests.
- `faultbed replay` cannot replay `@sim_test`s that use pytest fixtures; use `pytest --faultbed-replay` for those.

**Next: M4** (LLM and tool boundary): `CassetteTransport` (record/replay/strict, SSE), `ScriptedModel`, `@sim.tool`, an agent example, planted bug 8.

**Decisions closed (2026-12-05)**, under the human's delegation for decisions that do not hurt the core or the scope:
- DB on a temporary WAL file instead of in-memory (ADR-0005): accepted. It is more faithful to SQLite, and the scope is unchanged.
- No typer/jinja2 extras (ADR-0006): accepted. The CLI and report are complete with fewer dependencies.

**Open questions for the human**
- None right now.

## M2 (simulated infrastructure): acceptance checks met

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
