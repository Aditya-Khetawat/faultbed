# Design goals

What faultbed set out to do, and the numbers it is held to. The [ADRs](adr) record how each goal is met and where the implementation departs from the original plan. [benchmarks.md](benchmarks.md) has the measured results.

## Scope

faultbed tests **application-level timing bugs in async Python**: the duplicate webhook that charges twice, the crash between a payment call and its commit, the agent that repeats a tool call on resume. It runs the application's own code, unmodified, inside one simulated Python process. It does not simulate machines, networks or operating systems.

## What it must do

- <a id="replay"></a>**Choices and exact replay.** Every nondeterministic decision (a latency, a fault, which worker gets a request) goes through one choice source and is recorded. A run can be replayed from its recorded choices, and a replay is checked against the original run's trace hash. ([ADR-0004](adr/0004-choice-conventions.md))
- <a id="time"></a>**Virtual time.** Every clock the program can read follows the simulation's clock, and nothing waits in real time: ten virtual hours take seconds. ([ADR-0002](adr/0002-virtual-time-patching.md))
- <a id="guards"></a>**No silent nondeterminism.** What cannot be simulated (threads, sockets, subprocesses, blocking sleeps) fails loudly with guidance instead of running for real. `run_in_executor` runs its function inline.
- <a id="processes"></a>**Processes that crash.** Simulated processes own the tasks they start and can crash in two ways: killed (no cleanup) or gracefully (cleanup runs). They restart after a chosen delay; in-memory state is lost and durable state survives. ([ADR-0003](adr/0003-process-crash-semantics.md))
- <a id="infrastructure"></a>**Simulated infrastructure with faults.** Multi-worker ASGI apps, outbound HTTP, webhooks with at-least-once delivery, a queue with visibility timeouts, a key-value store and a SQL database, each with seeded faults: latency, crashes before or after an effect, lost responses, duplicates and reordering. ([ADR-0005](adr/0005-simulated-io-and-fault-model.md))
- <a id="llm"></a>**The LLM and tool boundary.** Model calls from the real SDKs can be recorded once and replayed offline, agent paths that were never recorded can be explored with scripted models, and tool calls are tracked as side effects. ([ADR-0007](adr/0007-llm-and-tool-boundary.md))
- <a id="invariants"></a>**Invariants.** Properties are checked after every step that changes state, plus "eventually" properties checked when the system is quiet.
- <a id="search"></a>**Search, shrinking and reports.** Hypothesis drives the search and shrinks a failure to the few decisions that cause it; the shrunk failure is verified by replay. A pytest plugin, a CLI and a self-contained HTML report make this usable. ([ADR-0006](adr/0006-search-shrinking-and-tooling.md))
- <a id="lint"></a>**A lint** that flags sources of nondeterminism in code before it is simulated.

## The correctness bar

**No impossible schedules.** Every failure faultbed reports must be a run that real asyncio could produce. So the ready queue stays FIFO, exactly as in asyncio, and the loop is checked against asyncio's own loop on generated programs. ([ADR-0001](adr/0001-no-ready-queue-reordering.md), `tests/runtime/test_conformance.py`, `tests/runtime/test_differential_fuzz.py`)

## Dependencies

Runtime dependencies are limited to hypothesis (search and shrinking), httpx (the HTTP layer the simulation routes) and time-machine (patching C-level clocks). Everything else, including the CLI and the HTML report, uses the standard library.

## Measurable targets

Ten planted bugs ([examples/planted_bugs](../examples/planted_bugs)), each with a buggy and a fixed version, are the yardstick. Results: [benchmarks.md](benchmarks.md).

| Target | Measured | Met |
|---|---|---|
| Determinism: identical trace hashes over 10,000 reruns | 30,000 reruns over 12 programs, all identical | yes |
| All 10 planted bugs found within the default budget | 10/10 with every one of 5 searches (200 examples each); median 55 ms to the first failure | yes |
| No false positives on the fixed versions | 0 in 5,000 seeded runs and 6,383 search examples | yes |
| At least 10× faster than a naive stress test on the median bug | median ≥ 269× (naive), ≥ 250× (naive plus faults) | yes |
| At least 90% median reduction in choice count after shrinking | 96.6% in *decisions*; 0% in raw choices | partly |
| Virtual time much faster than real time | 10 virtual hours in 2.0 s (18,170×) | yes |
| Every saved failure replays exactly | 10/10, 20 replays each, about 5% overhead | yes |

Shrinking is reported as "partly" met on purpose: the raw number of choices is mostly fixed by the program's structure (every statement draws a latency), so faultbed reduces *decisions*, the choices that differ from their benign default. Both numbers are published.

## Non-goals

- Reordering asyncio's ready queue to find more interleavings (it would report schedules asyncio cannot produce; see [ideas.md](ideas.md) for an opt-in version).
- Simulating real Postgres, Redis, threads or multiple OS processes ([limitations.md](limitations.md)).
- Ports to other languages.
