# Draft blog post (unpublished)

*Status: draft (2026-12-08). Numbers are from `docs/benchmarks.md` and `bug-reports/LOG.md` as of that date; check them again before publishing. Nothing here has been posted anywhere.*

---

# Testing the bugs that only happen on Tuesdays: deterministic simulation for async Python services and agents

A webhook provider delivers the same `payment_intent.succeeded` event twice, 40 ms apart. Two workers each check "have we processed this event?", each see "no", and the customer is charged twice. A queue consumer commits its database write, then crashes before it acks the message, and the next worker applies the message again. An agent asks for the same refund twice in one turn, and the two tool calls race.

None of these bugs shows up in an ordinary test run. The code is correct for the schedule the test happens to produce, which is the happy one: in order, no duplicates, no crash. In production, with thousands of events a day, the unlucky schedule happens eventually. When it does, the logs show the result but not the interleaving that caused it, and it does not happen again on demand.

faultbed is an attempt to make those schedules happen on demand, in a unit test, and to replay them exactly.

## The idea: one seed decides everything

Deterministic simulation testing (DST) is an old idea from FoundationDB, TigerBeetle and Antithesis: run the whole system inside a simulator where every source of nondeterminism comes from one seed. Then you can run millions of schedules, and any failure replays exactly from its seed.

For async Python the pieces are:

- **A virtual clock.** `asyncio.sleep(30)` returns immediately, because the loop jumps the clock to the next timer. A test can cover hours of retries, backoff and visibility timeouts in milliseconds.
- **One source of choices.** Every latency, every fault (crash here? lose this response? deliver this webhook twice?) and every pick between workers is an integer drawn from a *choice source*. With a seeded source, a run is a pure function of the seed. With a recording, it replays byte for byte. With Hypothesis, the choices become data that Hypothesis can search and shrink.
- **Patches and guards.** While a run is active, `time.time()`, `datetime.now()`, `random`, `uuid4()` and `os.urandom` follow the simulation. Anything that would escape it, such as a real socket, a thread or `time.sleep`, raises an error that says what to use instead.
- **Simulated infrastructure at the application level.** Your FastAPI app runs unmodified on several simulated worker processes. Outbound HTTP goes through a router, and the OpenAI and Anthropic SDKs work unchanged. There are webhook sources with at-least-once delivery, queues with visibility timeouts, a key-value store and SQLite. aiosqlite, and so SQLAlchemy's async engine, runs as simulated I/O. Faults are defined at that level: "the commit was applied but the response was lost", "the process was killed right after the payment API succeeded".

## The design decision that matters most: never reorder the ready queue

The obvious way to explore interleavings is to let the simulator pick which ready callback runs next. Several 2026 asyncio simulators do this by default. It finds races quickly, but it explores schedules that a real asyncio loop **can never produce**. asyncio runs ready callbacks in FIFO order, and real code relies on that: `Future` callbacks, `Event.set()` waking waiters in order, `Queue` hand-off. A tool that reorders them reports bugs that cannot happen. You then have to re-check each finding under FIFO, or teach users to distrust the output.

faultbed's first architecture decision ([ADR-0001](../docs/adr/0001-no-ready-queue-reordering.md)) goes the other way. The loop keeps asyncio's FIFO ready queue exactly, and nondeterminism comes in only where it does in production: **how long I/O takes, when timers fire, the order in which external events arrive, and when processes crash.** Every failure faultbed reports is a run that real asyncio could produce under some I/O timing. To check this, the loop was run against asyncio's own loop on 10,000 random programs, and the timestamped logs were identical.

The cost is that some races are reachable only through latency, so the latency distributions need enough resolution to make two completions coincide or swap. The planted-bug suite is the check that this is enough: ten classic bugs, and each has a fixed version that must pass the full search budget.

## Shrinking: from 63 decisions to the one that matters

A failing run might make hundreds of choices. Most are irrelevant: a 13 ms latency here, a 7 ms one there. faultbed counts a *decision* as a choice that differs from its benign default (no fault, the smallest latency). The shrinker, Hypothesis plus a minimizer of its own, removes decisions until only the necessary ones are left, then verifies the result by replaying it. The quickstart's double charge shrinks from 63 decisions to 4. Most planted bugs shrink to a single one, such as *the worker crashed right after the refund took effect*.

## Results

**Planted bugs.** Ten small services, each with a classic timing bug: a duplicate webhook that charges twice, `subscription.updated` arriving before `created`, a lost update, an oversold inventory, a retry without an idempotency key, a crash after an external call, a missing outbox, an agent re-running a tool on resume, a lock leaked on cancellation, and work that outlives a queue's visibility timeout. Each has a fixed version too. On one laptop ([benchmarks](../docs/benchmarks.md)):

- faultbed's search found **all ten**, with each of five Hypothesis seeds, within the default budget of 200 examples. The median time to the first failure was **55 ms**; the slowest bug took 750 ms.
- **No fixed version ever failed**, in 5,000 seeded runs and 6,383 search examples.
- **Shrinking:** a first failure makes a median of 24 decisions, and shrinking leaves a median of one (a 96.6% median reduction). Seven of the ten bugs come down to one decision, for example `http.payments.sim.crash_after_effect`, *the process died right after the payment API charged the card*.
- **Determinism:** 30,000 reruns across twelve programs gave identical trace hashes. Every saved artifact replayed its failure exactly. Replay costs about 5% over a normal run.
- **Virtual time:** ten virtual hours of timers take two seconds of wall time.

**Against a naive stress test.** I ran the same scenarios the way a hand-written stress test would: real waits, random timing, repeated for 60 seconds per bug. It found **3 of the 10**. The three were the plain races that happen on almost every run (a lost update, an oversell) and a retry bug. Even when I gave it faultbed's fault injection, drawn at random, it found 8 of 10 and was slower on every one: two bugs never completed a single run in 60 s, because one run has to wait out a real 30-second visibility timeout. The [method](../docs/adr/0010-benchmark-method-and-baseline.md) is deliberately generous to the baseline: it gets the same invariants and, in one variant, the same faults.

**Real code.** I hunted in seven open-source projects: openai-agents-python, langgraph, pydantic-ai, procrastinate, taskiq, faststream and lnbits. Each got a harness that runs the project's real code inside the simulation, and a campaign of thousands of seeds plus Hypothesis searches. The full log, including every campaign that found nothing, is in [`bug-reports/LOG.md`](../bug-reports/LOG.md).

- **procrastinate:** a one-shot worker with `concurrency > 1` can exit leaving jobs that share a lock stuck in `todo`. Reproduced with plain asyncio; a fix is sketched.
- **taskiq:** `InMemoryBroker.wait_all()` can return while retries are still running. I reported it on an open pull request that reworks `wait_all()`, and a maintainer fixed it there, with regression tests for both retry middlewares.
- **lnbits:** one finding, reported privately as the project's security policy asks. Details after it is fixed.
- **faststream:** rediscovered a real bug, then found it was already reported and fixed on `main`.
- **openai-agents-python, langgraph, pydantic-ai:** nothing found.

## What it did not do (yet)

- **One maintainer-confirmed finding so far.** All three reports have been submitted. taskiq's is confirmed and fixed in an open pull request; procrastinate's was reproduced on PostgreSQL by another contributor, and my fix is waiting for review. The goal was three confirmed bugs, so the count is one.
- **Three of seven projects: nothing.** The agent frameworks held up under every invariant I could think of. That is a real result, not a failure to report.
- **Shrinking misses the letter of its target.** The design goal was a 90% reduction in *choice count*. faultbed reduces *decisions* (choices that differ from their default) by 96.6%, but the raw number of choices barely changes, and sometimes grows, because a run with fewer faults still draws its timings. I think decisions are the right measure, since they are what a reader has to understand, but it is not the goal as written.
- **For plain races, a stress test does fine.** Two planted bugs fail on the very first, default schedule. faultbed still wins there, on speed and on the replayable artifact, but not on reach.
- **The baseline is not asyncio's own loop.** The planted services are built on faultbed's simulated infrastructure, so the baseline runs them on faultbed's loop, held to the wall clock. That is the fairest comparison I could build, and it is documented, but it is a deviation.
- **My own fix sketches were wrong at first.** The first fix I proposed for procrastinate still failed 17 of 3,000 patched runs. Running the campaign again with the fix applied caught it. Treat a fix as unverified until the simulation has searched it too.
- **faultbed had determinism bugs of its own.** A saved taskiq artifact stopped replaying because tasks were hashed by memory address, so set iteration order changed between runs. It is fixed now: tasks hash by creation order. The lesson: replay saved artifacts many times, and in fresh processes, before trusting them.
- **Boundaries.** SQLite only, not Postgres semantics. No real threads, subprocesses or sockets. The webhook model is generic, not vendor-specific.

## Try it

```
pip install faultbed fastapi pytest
```

The README has a five-minute quickstart. The cookbook covers webhooks, queues, agents and FastAPI with SQLAlchemy. `bug-reports/LOG.md` lists every project hunted, including the ones where nothing was found.
