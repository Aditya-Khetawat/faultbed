# ADR-0010: how the benchmarks are measured, and what the naive baseline is

- **Status:** Accepted (a decision taken under the delegation of 2026-12-05: it makes the comparison stricter for faultbed, not looser)
- **Date:** 2026-12-08

## Context

The brief (§8, §10) asks for time-to-bug on the ten planted bugs against a naive baseline: "the real asyncio loop, N concurrent requests, real `asyncio.sleep` jitter, repeated runs, with the same wall-clock budget".

The planted services are written against faultbed's simulated infrastructure: SimDB, SimKV, simulated HTTP, queues, webhooks and processes. Running them on asyncio's own loop would mean a second implementation of that infrastructure, one for real time. That is a different program, and the comparison would then measure the reimplementation as much as faultbed.

## Decision

**The baseline runs the same scenario, with the same infrastructure, the way a stress test would** (`bench/baseline_naive.py`):

- **Real time.** faultbed's loop runs with its clock held to the wall clock. Virtual time t is reached no earlier than start + t of real time, so every latency, timeout, backoff and restart delay costs real seconds. The loop runs callbacks in asyncio's order (ADR-0001), so the interleavings are those asyncio would produce for the same timings.
- **Unseeded randomness.** Every choice comes from `random.SystemRandom`, a fresh seed per run. Runs are repeated until one fails or the budget (60 s per bug by default) is spent. There is no search, shrinking or replay. A run that is still going when the budget ends is discarded.
- **Two variants:**
  - `naive`: latency jitter only (`faults.none()`) with the scenario's own concurrency. This is what an `asyncio.gather` stress test exercises.
  - `naive+faults`: the scenario's fault configuration (crashes, duplicate and reordered deliveries, lost responses), drawn at random. A plain stress test cannot inject these. It is a generous baseline: it isolates what virtual time and search add, beyond fault injection.
- **The baseline gets faultbed's invariants** (`at_most_once`, the scenario's checks), not just the final assertions a hand-written test would have. This also favours the baseline.

**faultbed's side** is `search()` with the default budget of `@sim_test` (200 examples), over five Hypothesis seeds, plus a plain seed sweep from seed 0. Time to first failure is wall time from the start of the search to the first failing example, before shrinking.

**Other measurements** (`bench/run_bench.py`):

- **Determinism:** reruns of one seed, comparing trace hashes. 10,000 each for the two examples CI checks, and 1,000 for each planted bug.
- **Throughput:** each fixed version over 500 seeds and three searches. This gives loop steps per second, runs and search examples per minute, and virtual seconds per wall second.
- **False positives:** the same fixed-version runs; any failure counts.
- **Replay:** the median wall time of a seeded run against a replay of its artifact, interleaved.

**`docs/benchmarks.md` is generated** from the committed JSON in `bench/results/` by `bench/render.py`, and states the machine.

## Alternatives

- **Reimplement the infrastructure on asyncio's loop.** This would follow the brief's wording, but the comparison would then turn on the quality of a second implementation, and its fault injection would be another thing to trust.
- **Compress time in the baseline** (shorter timeouts and delays). A stress test can do this, but only by changing the service's constants, which can hide or create bugs. The JSON records each baseline run's median length, so the effect of compressing time can be estimated from it.

## Consequences

- The detection numbers compare *the same program* under real time and randomness with faultbed's virtual time and search. Where the baseline finds a bug within the budget, the ratio is reported. Where it does not, the result is "not found in 60 s", not a ratio.
- A bug that needs a fault (a crash, a duplicate delivery) is out of reach of the `naive` variant by construction. That is the point the `naive+faults` variant is there to check.
- Timing numbers depend on the machine. They are measured on one developer laptop and recorded with it.
