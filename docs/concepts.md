# Concepts

This page grows with each milestone. Sections marked *(M2+)* describe planned behaviour.

## Determinism

A faultbed run is a pure function of **(program, choice sequence, configuration)**. Given the same three, every run produces a byte-identical **trace**: a list of JSON events (task created or finished, clock advanced, choice made, process started or crashed, plus anything the program records with `sim.loop.record(...)`), hashed with BLAKE2b. Determinism comes from four pieces:

1. **`SimEventLoop`**: an asyncio event loop with a FIFO ready queue (exactly asyncio's ordering, ADR-0001) and a virtual clock that jumps to the next timer instead of sleeping. It has been checked against asyncio's own loop on 10,000 random programs with identical timestamped logs (`tests/runtime/test_differential_fuzz.py`).
2. **Patches** while a run is active: wall-clock and monotonic time follow the virtual clock (ADR-0002); `random`, `os.urandom`, `secrets`, `uuid` and `os.getpid` are seeded; garbage collection is paused.
3. **Guards** that refuse anything that would escape: sockets, threads, subprocesses, `time.sleep` (see [limitations](limitations.md)).
4. **Choices** for every remaining decision.

`faultbed check-determinism TARGET --runs N` runs a program N times and replays the first run's choices. It passes only if all hashes are identical.

## Choices

Every nondeterministic decision is an integer `0 <= v < n` drawn under a descriptive kind: `sim.choices.choose(kind, n)`, `sim.choices.latency(kind, LatencyDist...)` and `sim.choices.chance(kind, p)`. Index 0 is always the benign option (ADR-0004). Three sources produce choices:

| Source | Use |
|---|---|
| `SeededChoices(seed)` | fast seed sweeps (`simulate(main, seed=...)`) |
| `HypothesisChoices(data)` | search and **shrinking**: Hypothesis minimises the choice sequence |
| `ReplayChoices(sequence)` | exact replay of a recorded run; any divergence raises `ReplayDivergence` |

## Processes and crashes

`sim.process(name, factory)` runs `factory()` as a simulated process. Tasks it spawns belong to it. `process.crash(mode="kill")` stops all of its work instantly, with no cleanup. `mode="graceful"` cancels its tasks so that `finally` blocks run. Either way it restarts after a delay drawn from the choices. Durable state created outside the process survives (ADR-0003).

## Replay artifacts

`SimResult.to_artifact(test_id)` stores the choice sequence, the configuration, the versions, the expected trace hash and the failure. `faultbed replay artifact.json` re-runs it and fails loudly if the trace hash differs.

## Faults, invariants and infrastructure *(M2+)*

Simulated ASGI workers, outbound HTTP, webhooks, queues, KV and SQLite, each with seeded faults; continuous invariants; and Hypothesis-driven search with shrinking and HTML reports.
