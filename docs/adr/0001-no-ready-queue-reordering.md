# ADR-0001: Never reorder asyncio's ready queue; inject nondeterminism only at I/O and timers

- **Status:** Accepted
- **Date:** 2026-12-05

## Context

A deterministic simulator must explore many executions of the same program to find timing bugs. There are two broad ways to get different executions from an asyncio program:

1. **Reorder the ready queue:** pick which ready callback runs next, rather than running them in the order they were scheduled.
2. **Vary the timing of the outside world:** when I/O completes, how timers jitter, the order in which external events (webhooks, queue messages) arrive, which worker handles a request, and when processes crash.

asyncio documents that callbacks scheduled with `call_soon` run in the order they were registered, and real programs rely on it. Examples are `Future` done-callbacks, `Event.set()` waking waiters in FIFO order, and `Queue` hand-off. Option 1 therefore explores schedules that a production asyncio loop can never produce, so it reports false positives. The prior-art survey (`docs/prior-art.md`) shows this is a live issue. Two of the closest tools (SimLoop and seedwright) reorder ready callbacks by default. Each then needs either a second "does this reproduce under FIFO?" search or a documented warning before a finding can be trusted.

In production, the nondeterminism in an async Python service comes from I/O latency, timer jitter, the order of external events, several worker processes, and crashes. It does not come from the event loop reordering its own ready queue.

## Decision

- `SimEventLoop` keeps a **strict FIFO ready queue**, exactly like asyncio's `BaseEventLoop`. Each iteration runs exactly the callbacks that were ready when the iteration started, in order. Callbacks scheduled during the iteration wait for the next one.
- **Every simulated I/O operation** (HTTP call, DB statement, queue receive, webhook delivery, LLM call) completes after a latency drawn from the `ChoiceSource`, in virtual time. Different latencies give different, realistic interleavings.
- Timers due at the same virtual instant fire **in insertion order** (ties are broken by a sequence number), unless a timer-jitter fault is enabled.
- When nothing is ready, the virtual clock jumps to the earliest pending timer. It never moves backwards and never sleeps in real time.
- Every result must be explainable as "a run real asyncio could have produced under some I/O timing". The planted-bug suite checks this: every `fixed/` version must pass the full search budget.

## Alternatives considered

- **Random ready-queue scheduling, plus a FIFO re-check of each finding** (SimLoop's approach). This finds pure scheduling races faster, but every finding has to be confirmed separately, and a failed confirmation wastes the user's time. Rejected as the default. It might return later as an explicitly labelled, off-by-default "adversarial" mode (see `docs/ideas.md`), never mixed into normal results.
- **PCT or DPOR over ready callbacks** (seedwright). These are powerful for small protocol implementations, but they explore the same infeasible orders as above. DPOR also needs a model of independence that does not fit arbitrary application code. Rejected for v0.1.
- **Real asyncio with randomised `sleep` jitter** (the "naive baseline"). It isn't reproducible and gives no control over I/O completion order. We keep it only as the benchmark baseline (`bench/baseline_naive.py`).

## Consequences

- **No false positives from infeasible scheduling.** This is a headline guarantee in the README.
- Bugs that need two operations to complete "at once" are reached by varying latency. Latency distributions therefore need enough resolution, and search must be able to make two completions coincide or swap. `ChoiceSource.latency` must make "equal" and "just before / just after" reachable outcomes, not measure-zero events.
- Code that takes no `await` between a read and a write is never interleaved, matching real asyncio. CPU-bound slowness is not modelled unless a process is explicitly paused or crashed.
- The loop needs a small number of private asyncio hooks: running a `Handle`, being notified when a `TimerHandle` is cancelled, and setting the running loop. These are isolated in `faultbed/runtime/_compat.py` and tested on each supported Python version.
