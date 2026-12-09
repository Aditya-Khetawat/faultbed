# ADR-0004: Choice conventions: index 0 is benign, latencies are discrete, the seed is a choice

- **Status:** Accepted
- **Date:** 2026-12-05

## Context

Every nondeterministic decision goes through `ChoiceSource.choose(kind, n)` ([design goals](../design-goals.md#replay)). Three choices are available: `SeededChoices`, `HypothesisChoices` and `ReplayChoices`. Hypothesis shrinks integers towards 0 and sequences towards shorter. The patched `random` and `os.urandom` also need a seed that replays exactly.

## Decision

1. **Index 0 is always the benign option:** the lowest latency, no fault, the first candidate. `chance(kind, p)` returns True only for the top `p` fraction of `range(1000)`, so 0 means "no fault". A probability of 0 or 1 consumes no choice. Shrinking towards 0 therefore removes faults and delays, and a shrunk failure reads as "the minimal deviations from the happy path".
2. **Latencies are discrete** (`LatencyDist`: ascending values, uniform steps by default). Equal and adjacent completion times are then reachable outcomes rather than measure-zero events (ADR-0001, Consequences).
3. **The seed for patched randomness is drawn as the first choice** (`"sim.seed"`, range 2^32). The replay artifact therefore needs nothing but the choice sequence, and Hypothesis shrinks the seed to 0 when it does not matter.
4. **Every choice is recorded and traced** (a `choice` event with the kind, n and value). `ReplayChoices` checks the kind and n at each step and raises `ReplayDivergence` on the first mismatch. The `Sim` re-raises a divergence even if the program swallowed it, and also raises one if the program makes fewer choices than were recorded.
5. Failures compare equal across replays by kind, exception type, invariant, virtual time and trace position, **not by message**, because messages can contain object addresses.

## Consequences

- Fault models (ADR-0005) must put the benign outcome at index 0 (for example `deliver_to_worker` index 0 = the first worker, `duplicate` index 0 = no duplicate).
- Choice kinds should be stable, descriptive strings that include the component name (for example `process.worker.restart_delay`). Divergence messages and the HTML report rely on them.
