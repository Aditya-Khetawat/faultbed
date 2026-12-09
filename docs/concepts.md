# Concepts

How faultbed works, from the runtime up. For worked examples, see the [cookbook](cookbook.md); for what is not simulated, see [limitations](limitations.md).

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

## Simulated I/O and faults

Every simulated operation goes through one primitive, `Sim.io` (ADR-0005). It sleeps for a latency chosen from the component's `LatencyDist`, then has a chance to crash the calling process *before* the effect. It applies the effect atomically, then has a chance to crash *after* the effect (the caller never learns of it). For network operations it may then lose the response, and finally it sleeps for the response latency. Fault rates live in `SimConfig(faults=...)`. Presets include `faults.none()`, `faults.webhooks(...)` and `faults.crashes(rate)`.

| Component | API | Faults |
|---|---|---|
| ASGI workers | `api = sim.asgi(app_or_factory, workers=N, lifespan="auto")`, `api.client()`, `api.url(path)` | worker chosen per request; lifespan startup before serving, shutdown on graceful stops; worker crash fails in-flight requests; dead workers refuse |
| Outbound HTTP | `sim.http.route(host, handler_or_service)`; every `httpx.AsyncClient` is routed | latency, 503, response lost, client timeouts in virtual time (the server keeps working) |
| Webhooks | `src = sim.event_source(name, target=url)`, `await src.emit(type, obj)`, `GET <name>.provider.sim/objects/<id>` | at-least-once with backoff; duplicate (may overlap), reorder, delay, drop |
| Queue | `q = sim.queue(name, visibility_timeout=30)`: `send`, `receive`, `ack`, `extend` | redelivery after the visibility timeout; duplicate delivery; reorder |
| KV | `sim.kv`: `get`, `set`, `delete`, `set_if_absent`, `compare_and_set`, `incr`, TTL | latency, crash points |
| SQL | `conn = await sim.db.connect()`: `execute`, `fetchone`, `scalar`, `transaction()`; `sim.db.count(...)` for invariants | per-statement latency, crash before/after effect (open transactions roll back), BUSY retry |

## Invariants and liveness

- `@sim.invariant` (or `sim.invariant(check)`) runs after every loop step that changed durable state or recorded a side effect (`sim.effect(key)`). A violation stops the run at that virtual instant, and the failure names the invariant.
- Helpers: `at_most_once(key)`, `exactly_once(key)` (at quiescence), `monotonic(fn)` and `converges_to(actual, expected)` (at quiescence).
- `await sim.run_until_quiet(max_virtual_time=...)` waits until no infrastructure work is pending, then runs the quiescence checks. `sim.eventually(pred, within=...)` and `await sim.wait_until(pred, timeout=...)` express liveness. Missing the bound is a `liveness` failure.
- `faultbed.sweep(main, seeds=N, config=...)` runs seeds in order until the first failure.

## Search, shrinking and verification

`faultbed.search(main, config=..., max_examples=200)` lets Hypothesis choose every decision of every run (`HypothesisChoices`). When a run fails, Hypothesis shrinks its choice sequence towards 0: fewer faults, shorter delays (ADR-0004). Each failure *signature* (kind plus invariant or exception type) is its own exception class, so shrinking never wanders to a different bug (ADR-0006). The smallest run with the first failure's signature is then **verified**: it is replayed from its recorded choices and must give the same signature and trace hash. Only then is it saved as `.faultbed/failures/<test>-<hash>.json` with an HTML report next to it.

After Hypothesis's shrink (time-boxed), faultbed's own minimizer removes groups of decisions addressed as `(kind, occurrence)` and lowers the remaining values (ADR-0007), so long runs also shrink to their cause.

Shrinking is measured in **decisions**, the choices that deviate from the benign default. The raw number of choices is mostly fixed by the program's structure, because every statement always draws its latency.

## pytest

```python
@faultbed.sim_test(examples=200, faults=faultbed.faults.webhooks(duplicate=0.5))
async def test_something(sim: faultbed.Sim, tmp_path) -> None: ...
```

- `examples=N` (the default, 200) runs a Hypothesis search. `seeds=N` runs a plain seed sweep, which is faster but does not shrink.
- Other fixtures may follow `sim`. They are created once per test, outside the simulation.
- Options: `--faultbed-examples N`, `--faultbed-derandomize` (the default when `$CI` is set), `--faultbed-dir`, `--faultbed-no-save`, and `--faultbed-replay ARTIFACT`, which replays a saved failure in the test it came from.

## Agents: the LLM and tool boundary

The OpenAI and Anthropic SDKs run **unmodified** inside a simulation: their default HTTP clients (built on `httpx2`) are routed like any other (ADR-0007). Point their API host at a model:

```python
from faultbed.llm import Cassette, ModelRequest, Reply, ScriptedModel


def policy(req: ModelRequest) -> Reply:
    if not req.called("send_refund"):
        return Reply.tool("send_refund", order_id="o-1", amount=25)
    return Reply.text("Refund issued.")


sim.http.route("api.openai.com", ScriptedModel(policy))  # explore: any path, no API key
sim.http.route("api.openai.com", Cassette.load("c.json"))  # replay: exactly what was recorded
```

- **Record** once, outside a simulation: `with faultbed.llm.recording("c.json", hosts=["api.openai.com"]): run_agent()`. This works against the real API, a local model (Ollama's OpenAI-compatible endpoint), or a `ScriptedModel` given as `upstream=` to build fixtures without a key.
- **Replay**: `mode="strict"` fails on any request that was not recorded, and `mode="replay"` falls back to a `ScriptedModel` when faults take the agent off the recorded path.
- **Tools**: `@faultbed.tool(effect="refund:{order_id}")` records each call and its side effect, so `sim.invariant(at_most_once("refund:o-1"))` holds tools to their contract.
- See `examples/agent_refunds` (a checkpointing refund agent, its committed cassette and the exploration scenario) and planted bug 8.

## CLI, report and lint

`faultbed run | replay | report | check-determinism | lint`. `replay` and `report` load the target named in the artifact only if it is a file inside the current project, and they always replay with guards on (artifacts are shared files). The HTML report is one self-contained file. It leads with the failure and the replay command, then says what happened in a few numbered sentences built from the trace (faults, deliveries, crashes, restarts, requests and side effects up to the failure), lists the decisions (each linked to its trace event), draws a timeline in event order with one lane per process or component, a lane for decisions and a cursor at the failure, and ends with the full event table, filterable, with bookkeeping events behind a checkbox. The lint flags `time.sleep`, threads, subprocesses, raw sockets, global `random`, time captured at import, sync DB/HTTP drivers inside `async def`, `asyncio.get_event_loop()`, `from time import monotonic` and iteration over `asyncio.all_tasks()`. Silence a line with `# faultbed: ignore[FB005]`.
