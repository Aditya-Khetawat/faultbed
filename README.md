# faultbed

**Deterministic simulation testing for the timing bugs in async Python services and AI agents.**

A webhook is delivered twice and the customer is charged twice. A `subscription.updated` event arrives before `created`. A process crashes after the payment API succeeded but before the result was committed, and the retry pays again. An agent resumes from a checkpoint and re-sends a refund.

These bugs pass code review and CI because ordinary tests run one schedule: the happy, in-order, no-crash one. faultbed runs your **unmodified** async code inside a simulated world. Time is virtual. HTTP calls, database statements, webhook deliveries, queue messages, LLM calls and crashes are all timed from a seed. Invariants are checked after every step, and any failure replays exactly and shrinks to a minimal schedule.

> **Status: pre-alpha (milestone M2 done).** The runtime core and the simulated infrastructure work: ASGI workers, outbound HTTP, webhooks, queue, KV and SQLite with seeded faults, plus invariants and liveness checks. Seven planted bugs are found and their fixed versions pass ([examples/planted_bugs](examples/planted_bugs)). The pytest plugin (`@sim_test`), Hypothesis search and shrinking, the HTML report and lint are M3, so the "Planned API" section below is still partly ahead of the code. Progress is tracked in [STATUS.md](STATUS.md).

## What works today

```python
import asyncio
from faultbed import LatencyDist, Sim, simulate


async def main(sim: Sim) -> int:
    balance = {"v": 100}

    async def withdraw(amount: int) -> None:
        await asyncio.sleep(sim.choices.latency("request", LatencyDist.uniform(0, 1, 11)))
        current = balance["v"]  # read...
        await asyncio.sleep(sim.choices.latency("db", LatencyDist.uniform(0, 1, 11)))
        balance["v"] = current - amount  # ...modify-write across an await

    await asyncio.gather(withdraw(30), withdraw(50))
    assert balance["v"] == 20, f"lost update: {balance['v']}"
    return balance["v"]


failing = next(r for seed in range(100) if not (r := simulate(main, seed=seed)).ok)
failing.to_artifact("lost_update").save(".faultbed/lost_update.json")  # exact replay
```

```
faultbed run path/to/file.py:main --seed 3 --save run.json
faultbed replay run.json
faultbed check-determinism path/to/file.py:main --runs 10000
```

## What makes faultbed different

Deterministic simulation for plain asyncio is no longer new: several Python libraries appeared in 2026 (see the comparison below). faultbed aims at the layer above them.

1. **Application-level fault models.** A multi-worker ASGI app (FastAPI or Starlette, unmodified); webhooks with at-least-once delivery, duplicates and reordering; queues with visibility timeouts; a SQL database with a yield point per statement, crash mid-transaction and "commit applied but response lost". Other tools simulate TCP sockets and disks, not these semantics.
2. **The LLM and tool boundary.** Record and replay through `httpx` transports, a `ScriptedModel` for offline exploration of agent paths, and `@sim.tool` effect tracking, so "the refund tool takes effect at most once" is a one-line invariant.
3. **No false positives from impossible schedules.** faultbed never reorders asyncio's ready queue ([ADR-0001](docs/adr/0001-no-ready-queue-reordering.md)). Every failure it reports is a run real asyncio could produce under some I/O timing.
4. **Hypothesis as the search and shrinking engine,** so it shares the example database and shrinker you already use for property tests.
5. **Evidence from real code.** Success is judged by bugs that maintainers of real open-source projects confirm. They will be logged honestly in `bug-reports/LOG.md`, including campaigns that find nothing.

## Planned API (not implemented yet)

```python
import faultbed
from myapp.main import app  # unmodified FastAPI app
from myapp.db import Charge


@faultbed.sim_test(
    seeds=500, faults=faultbed.faults.webhooks(duplicate=0.2, reorder=0.3, crash=0.05)
)
async def test_no_double_charge(sim: faultbed.Sim):
    api = sim.asgi(app, workers=2)
    stripe = sim.event_source("stripe", target=api.url("/webhooks/stripe"))
    await stripe.emit("payment_intent.succeeded", {"id": "pi_1", "amount": 500})

    @sim.invariant
    def at_most_one_charge():
        assert sim.db.count(Charge, payment_intent="pi_1") <= 1

    await sim.run_until_quiet(max_virtual_time=600)
    assert sim.db.count(Charge, payment_intent="pi_1") == 1
```

## Prior art

The full survey, with sources and caveats, is in [docs/prior-art.md](docs/prior-art.md). All rows come from the projects' own documentation. None of these tools has been run by us.

| Tool | Unmodified async Python | Webhook/queue fault models | LLM/tool record and replay | Hypothesis shrinking | Maintainer-confirmed bugs |
|---|---|---|---|---|---|
| **faultbed** (goal) | Yes | Yes | Yes | Yes | Goal: at least 3 |
| [SimLoop (Usman-Siddiqi)](https://github.com/Usman-Siddiqi/SimLoop) | Yes | Network and simulated servers only | No | Own shrinker | 45 library bugs it calls confirmed; by its own account none reported upstream yet |
| [seedwright](https://github.com/VideoGameOutlaw/seedwright) | Yes | Network, disk, power loss | No | Own 1-minimal shrinker | Planted bugs only |
| [simloop (dhruvl)](https://github.com/dhruvl/simloop), [detloop](https://github.com/raunaksahahere/detloop), [seedloop](https://github.com/klimavojtech2002/seedloop), simloom, Detangle | Yes (seedloop: logic only) | Network | No | No / own | Not claimed |
| [deterministic-agent-simulator](https://github.com/rouviere-german/deterministic-agent-simulator) | No (agent written against its ports) | Inside its own fake world | Seeded fake LLM | Own | Not claimed |
| [Antithesis](https://antithesis.com) | Any language (hypervisor) | Via SDK | No | Own | Yes (commercial, closed) |
| Go DST (faultline, seedfall, go-dst-kit, gosim); Rust (madsim, turmoil, shuttle) | Not Python | Network | No | No | Varies |
| Hypothesis stateful testing | No control of time or scheduling | No | No | Yes | Widely used |
| VCR.py, pytest-recording, LLM cassette libraries | n/a | No | Yes | No | n/a |
| Temporal / DBOS replay testing | Only their own workflows | Their own retries | No | No | n/a |

## Limitations (planned v0.1 boundary)

- Real threads, subprocesses, real Postgres/Redis and multiple OS processes are **not** simulated. Using them inside a simulation fails loudly.
- `run_in_executor` runs the function inline. This under-approximates thread-pool concurrency, for example FastAPI's synchronous endpoints.
- The database is SQLite with SQLite semantics. faultbed does not claim Postgres isolation behaviour.
- The webhook fault model is generic. It does not faithfully model any specific vendor.

Full list: [docs/limitations.md](docs/limitations.md). Concepts: [docs/concepts.md](docs/concepts.md).

## License

Apache-2.0
