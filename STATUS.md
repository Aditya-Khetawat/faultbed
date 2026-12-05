# Status

## Current milestone: M1 (deterministic runtime core): acceptance checks met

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
