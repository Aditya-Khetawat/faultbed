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

## Simulated I/O and faults (M2)

Every simulated operation goes through one primitive, `Sim.io` (ADR-0005). It sleeps for a latency chosen from the component's `LatencyDist`, then has a chance to crash the calling process *before* the effect. It applies the effect atomically, then has a chance to crash *after* the effect (the caller never learns of it). For network operations it may then lose the response, and finally it sleeps for the response latency. Fault rates live in `SimConfig(faults=...)`. Presets include `faults.none()`, `faults.webhooks(...)` and `faults.crashes(rate)`.

| Component | API | Faults |
|---|---|---|
| ASGI workers | `api = sim.asgi(app_or_factory, workers=N)`, `api.client()`, `api.url(path)` | worker chosen per request; worker crash fails in-flight requests; dead workers refuse |
| Outbound HTTP | `sim.http.route(host, handler_or_service)`; every `httpx.AsyncClient` is routed | latency, 503, response lost, client timeouts in virtual time (the server keeps working) |
| Webhooks | `src = sim.event_source(name, target=url)`, `await src.emit(type, obj)`, `GET <name>.provider.sim/objects/<id>` | at-least-once with backoff; duplicate (may overlap), reorder, delay, drop |
| Queue | `q = sim.queue(name, visibility_timeout=30)`: `send`, `receive`, `ack`, `extend` | redelivery after the visibility timeout; duplicate delivery; reorder |
| KV | `sim.kv`: `get`, `set`, `delete`, `set_if_absent`, `compare_and_set`, `incr`, TTL | latency, crash points |
| SQL | `conn = await sim.db.connect()`: `execute`, `fetchone`, `scalar`, `transaction()`; `sim.db.count(...)` for invariants | per-statement latency, crash before/after effect (open transactions roll back), BUSY retry |

## Invariants and liveness (M2)

- `@sim.invariant` (or `sim.invariant(check)`) runs after every loop step that changed durable state or recorded a side effect (`sim.effect(key)`). A violation stops the run at that virtual instant, and the failure names the invariant.
- Helpers: `at_most_once(key)`, `exactly_once(key)` (at quiescence), `monotonic(fn)` and `converges_to(actual, expected)` (at quiescence).
- `await sim.run_until_quiet(max_virtual_time=...)` waits until no infrastructure work is pending, then runs the quiescence checks. `sim.eventually(pred, within=...)` and `await sim.wait_until(pred, timeout=...)` express liveness. Missing the bound is a `liveness` failure.
- `faultbed.sweep(main, seeds=N, config=...)` runs seeds in order until the first failure. Hypothesis-driven search and shrinking come in M3.
