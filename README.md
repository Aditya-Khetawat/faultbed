# faultbed

[![PyPI](https://img.shields.io/pypi/v/faultbed)](https://pypi.org/project/faultbed/)
[![Python](https://img.shields.io/pypi/pyversions/faultbed)](https://pypi.org/project/faultbed/)
[![CI](https://github.com/Aditya-Khetawat/faultbed/actions/workflows/ci.yml/badge.svg)](https://github.com/Aditya-Khetawat/faultbed/actions/workflows/ci.yml)
[![License](https://img.shields.io/pypi/l/faultbed)](LICENSE)
[![Website](https://img.shields.io/badge/website-faultbed-c6f19d)](https://aditya-khetawat.github.io/faultbed/)

**Deterministic simulation testing for the timing bugs in async Python services and AI agents.**

A webhook is delivered twice and the customer is charged twice. A `subscription.updated` event arrives before `created`. A process crashes after the payment API succeeded but before the result was committed, and the retry pays again. An agent resumes from a checkpoint and re-sends a refund.

These bugs pass code review and CI because ordinary tests run one schedule: the happy, in-order, no-crash one. faultbed runs your **unmodified** async code inside a simulated world. Time is virtual. HTTP calls, database statements, webhook deliveries, queue messages, LLM calls and crashes are all timed from a seed. Invariants are checked after every step, and any failure replays exactly and shrinks to a minimal schedule.

> **Status: alpha (0.1.2).** The deterministic runtime, simulated infrastructure (ASGI workers, HTTP, webhooks, queues, KV, SQLite, aiosqlite and so SQLAlchemy async), seeded faults, invariants, Hypothesis search plus shrinking, the pytest plugin, the HTML report, the CLI, the lint, and the LLM/tool boundary all work. The API may still change before 1.0. Measured results: [docs/benchmarks.md](docs/benchmarks.md). Progress: [STATUS.md](STATUS.md).

## Quickstart (about five minutes)

**1. Install** [faultbed from PyPI](https://pypi.org/project/faultbed/). Python 3.12 or 3.13. FastAPI is needed for this example only.

```
pip install faultbed fastapi pytest
```

**2. A webhook handler with a bug.** Copy [`examples/quickstart/billing.py`](examples/quickstart/billing.py). It charges once per `payment_intent.succeeded` event, but "already processed?" and the inserts are separate statements.

**3. A faultbed test.** Copy [`examples/quickstart/test_billing.py`](examples/quickstart/test_billing.py):

```python
import faultbed
from billing import SCHEMA, make_app
from faultbed import Sim


@faultbed.sim_test(examples=200, faults=faultbed.faults.webhooks(duplicate=0.5))
async def test_no_double_charge(sim: Sim) -> None:
    sim.db.executescript(SCHEMA)
    api = sim.asgi(lambda: make_app(sim), workers=2)  # two simulated worker processes
    stripe = sim.event_source("stripe", target=api.url("/webhooks/stripe"))

    @sim.invariant  # checked after every step that changes the database
    def at_most_one_charge() -> None:
        n = sim.db.count("charges", payment_intent="pi_1")
        assert n <= 1, f"pi_1 charged {n} times"

    await stripe.emit("payment_intent.succeeded", {"id": "pi_1", "amount": 500})
    await sim.run_until_quiet(max_virtual_time=600)  # liveness bound, in virtual seconds
    assert sim.db.count("charges", payment_intent="pi_1") == 1
```

**4. Run it.** Your numbers will differ: the search is randomized on each run (use `--faultbed-derandomize` for a fixed one). The shape is the same.

```
$ pytest test_billing.py
E   faultbed.testing.SimulationFailure: faultbed: invariant 'at_most_one_charge' violated at virtual t=0.012s (found at example 3 after 0.63s)
      pi_1 charged 2 times
      shrunk 63 decisions -> 4 (65 -> 36 choices):
           1. webhooks.stripe.duplicate = 500/1000
           7. http.api.sim.latency = 1/50
          11. db.connect.latency = 6/50
          24. db.execute.latency = 5/50
      replay:  faultbed replay .faultbed/failures/test_no_double_charge-8014d628.json
      report:  .faultbed/failures/test_no_double_charge-8014d628.html
```

faultbed ran your unmodified FastAPI handler on two simulated workers, in virtual time. It let the provider deliver the event twice, found a schedule in which both deliveries pass the check before either commits, and shrank 63 fault and timing decisions down to the 4 that matter. Open the `.html` report to see the timeline. `faultbed replay <artifact>` re-runs exactly that failure, byte for byte.

**5. Fix it and run again.** Claim the event and charge in one transaction, so that the claim is atomic. Replace the handler in `billing.py` with:

```python
    @app.post("/webhooks/stripe")
    async def stripe_webhook(request: Request) -> dict[str, str]:
        event = await request.json()
        conn = await sim.db.connect()
        try:
            async with conn.transaction("immediate"):
                claimed = await conn.execute(
                    "insert or ignore into processed_events values (?)", (event["id"],)
                )
                if claimed.rowcount == 0:
                    return {"status": "duplicate"}
                intent = event["data"]["object"]
                await conn.execute(
                    "insert into charges (payment_intent, amount) values (?, ?)",
                    (intent["id"], intent["amount"]),
                )
            return {"status": "charged"}
        finally:
            await conn.close()
```

`pytest test_billing.py` now passes all 200 examples.

More recipes (webhooks out of order, crashed queue consumers, an agent that repeats a tool call, FastAPI with SQLAlchemy) are in the [cookbook](docs/cookbook.md).

Other commands:

```
faultbed run path/to/file.py:main --seed 3 --save run.json   # one run of an async def main(sim)
faultbed replay run.json                                     # exact replay; fails if anything changed
faultbed report run.json                                     # HTML report with a timeline
faultbed check-determinism path/to/file.py:main --runs 1000
faultbed lint src/                                           # flags time.sleep, threads, sync drivers in async code, ...
pytest --faultbed-examples 1000 --faultbed-derandomize       # bigger, reproducible search (CI)
```

Exit codes: `run` and `check-determinism` return 1 when the run fails or is not deterministic, and `lint` when it has findings. `replay` and `report` return 0 when the saved failure **reproduced exactly** (the failure itself is expected) and 2 when the run diverged from the artifact.

## What makes faultbed different

Deterministic simulation for plain asyncio is no longer new: several Python libraries appeared in 2026 (see the comparison below). faultbed aims at the layer above them.

1. **Application-level fault models.** A multi-worker ASGI app (FastAPI or Starlette, unmodified); webhooks with at-least-once delivery, duplicates and reordering; queues with visibility timeouts; a SQL database with a yield point per statement, crash mid-transaction and "commit applied but response lost". Other tools simulate TCP sockets and disks, not these semantics.
2. **The LLM and tool boundary.** The OpenAI and Anthropic SDKs run unmodified inside the simulation. Record an agent's model calls once and replay them offline (identical trace, no API key), or explore paths that were never recorded with a `ScriptedModel`. `@faultbed.tool` turns "refund at most once" into an invariant. See [examples/agent_refunds](examples/agent_refunds).
3. **No false positives from impossible schedules.** faultbed never reorders asyncio's ready queue ([ADR-0001](docs/adr/0001-no-ready-queue-reordering.md)). Every failure it reports is a run real asyncio could produce under some I/O timing. This was checked against asyncio's own loop on 10,000 random programs.
4. **Hypothesis as the search engine, plus a minimizer**, so failures shrink to their cause. All ten planted bugs ([examples/planted_bugs](examples/planted_bugs)) are found within the default budget, in a median of 55 ms of wall time (the slowest, 750 ms). Most shrink to a single decision, such as *the worker crashed right after the refund took effect*, and each is verified by replay. No fixed version fails (5,000 seeded runs and 6,383 search examples). The same scenarios run as a plain stress test (real time, random timing, 60 s per bug) found 3 of the 10, and 8 when the faults were drawn at random too. See [benchmarks](docs/benchmarks.md), including where a plain stress test does as well.
5. **Evidence from real code.** faultbed was used to hunt bugs in seven open-source projects. The results so far are below, including the campaigns that found nothing.

## Results on real code

Every repository tried is logged in [bug-reports/LOG.md](bug-reports/LOG.md). **One finding is confirmed by a maintainer:** a taskiq maintainer [fixed it](https://github.com/taskiq-python/taskiq/pull/643#issuecomment-7680513028) in their open PR #643, with regression tests for it. All three have been submitted: taskiq and procrastinate publicly, lnbits privately.

| Project | Result |
|---|---|
| openai-agents-python, langgraph, pydantic-ai | nothing found (3,000-seed sweeps plus Hypothesis searches each) |
| procrastinate | submitted ([#1701](https://github.com/procrastinate-org/procrastinate/issues/1701)), reproduced on PostgreSQL by another user, fix in [#1703](https://github.com/procrastinate-org/procrastinate/pull/1703): a one-shot worker with `concurrency > 1` leaves jobs that share a lock in `todo` |
| taskiq | **confirmed** ([comment on PR #643](https://github.com/taskiq-python/taskiq/pull/643#issuecomment-7517706779); a maintainer [fixed it](https://github.com/taskiq-python/taskiq/pull/643#issuecomment-7680513028) in that PR, not merged yet): `InMemoryBroker.wait_all()` returns while retries are still running |
| faststream | rediscovered a known bug, already fixed on `main`; nothing new on `main` |
| lnbits | one finding, reported privately on 2026-12-08 as the project's security policy asks; details after disclosure |

### Reproduce a finding yourself

The taskiq finding needs only this repository and taskiq 0.13.0. With faultbed installed:

```
git clone https://github.com/Aditya-Khetawat/faultbed && cd faultbed
pip install faultbed taskiq==0.13.0
python bug-reports/repro/taskiq_wait_all_retry.py         # plain asyncio, no faultbed
faultbed replay bug-reports/artifacts/taskiq-1-728d4a83.json --target hunts/taskiq/tq_harness.py:main
faultbed report bug-reports/artifacts/taskiq-1-728d4a83.json --target hunts/taskiq/tq_harness.py:main
```

The replay re-runs the shrunk failing schedule exactly and checks its trace hash. The artifact was recorded on Python 3.12, and other Python versions warn that the trace may differ. [bug-reports/taskiq-1.md](bug-reports/taskiq-1.md) explains the bug. To see one of the ten planted bugs found, shrunk and replayed (from the same clone, with `pip install faultbed fastapi`):

```
python examples/planted_bugs/run.py crash_after_external_call            # finds and shrinks it
python examples/planted_bugs/run.py crash_after_external_call --replay .faultbed/failures/<artifact>.json
python examples/planted_bugs/run.py crash_after_external_call --fixed    # the fix passes
```

## Prior art

The full survey, with sources and caveats, is in [docs/prior-art.md](docs/prior-art.md). All rows come from the projects' own documentation. None of these tools has been run by us.

| Tool | Unmodified async Python | Webhook/queue fault models | LLM/tool record and replay | Hypothesis shrinking | Maintainer-confirmed bugs |
|---|---|---|---|---|---|
| **faultbed** | Yes | Yes | Yes | Yes | 1 (taskiq; 3 reported, see above) |
| [SimLoop (Usman-Siddiqi)](https://github.com/Usman-Siddiqi/SimLoop) | Yes | Network and simulated servers only | No | Own shrinker | 45 library bugs it calls confirmed; by its own account none reported upstream yet |
| [seedwright](https://github.com/VideoGameOutlaw/seedwright) | Yes | Network, disk, power loss | No | Own 1-minimal shrinker | Planted bugs only |
| [simloop (dhruvl)](https://github.com/dhruvl/simloop), [detloop](https://github.com/raunaksahahere/detloop), [seedloop](https://github.com/klimavojtech2002/seedloop), simloom, Detangle | Yes (seedloop: logic only) | Network | No | No / own | Not claimed |
| [deterministic-agent-simulator](https://github.com/rouviere-german/deterministic-agent-simulator) | No (agent written against its ports) | Inside its own fake world | Seeded fake LLM | Own | Not claimed |
| [Antithesis](https://antithesis.com) | Any language (hypervisor) | Via SDK | No | Own | Yes (commercial, closed) |
| Go DST (faultline, seedfall, go-dst-kit, gosim); Rust (madsim, turmoil, shuttle) | Not Python | Network | No | No | Varies |
| Hypothesis stateful testing | No control of time or scheduling | No | No | Yes | Widely used |
| VCR.py, pytest-recording, LLM cassette libraries | n/a | No | Yes | No | n/a |
| Temporal / DBOS replay testing | Only their own workflows | Their own retries | No | No | n/a |

## Limitations (v0.1)

- Real threads, subprocesses, real Postgres/Redis and multiple OS processes are **not** simulated. Using them inside a simulation fails loudly.
- `run_in_executor` runs the function inline. This under-approximates thread-pool concurrency, for example FastAPI's synchronous endpoints.
- The database is SQLite with SQLite semantics (SimDB, or your own aiosqlite/SQLAlchemy code). faultbed does not claim Postgres isolation behaviour, and drivers that open sockets (asyncpg) are refused.
- The webhook fault model is generic. It does not faithfully model any specific vendor.

Full list: [docs/limitations.md](docs/limitations.md). Concepts: [docs/concepts.md](docs/concepts.md). Recipes: [docs/cookbook.md](docs/cookbook.md). Design decisions: [docs/adr](docs/adr). API reference: [aditya-khetawat.github.io/faultbed/api](https://aditya-khetawat.github.io/faultbed/api/faultbed.html).

## License

Copyright 2026 Aditya Khetawat. Licensed under the [Apache License, Version 2.0](LICENSE); see also [NOTICE](NOTICE).
