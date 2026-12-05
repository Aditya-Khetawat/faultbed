# ADR-0006: Search, shrinking, failure signatures and dependency-free tooling (M3)

- **Status:** Accepted. The deviation from the brief was approved on 2026-12-05 under the human's standing delegation: deviations that do not hurt the core or the scope may be decided independently.
- **Date:** 2026-12-05

## Context

M3 turns the runtime into a testing tool: Hypothesis search and shrinking (brief §5.9), a pytest plugin, a CLI, an HTML report and a lint. Probing Hypothesis on the planted bugs turned up three problems.

1. **Overrun.** A long simulation (a worker that polls the DB every second for 300 virtual seconds) can draw more choices than Hypothesis allows per example. Hypothesis then raises `StopTest` from inside `data.draw()`. That is a `BaseException` raised inside an asyncio task, which the loop reports as a stray callback error.
2. **Shrinking can change the bug.** All failures used to raise the same exception from the same line, so Hypothesis treated "invariant A violated" and "liveness B" as one bug. It shrank `crash_after_external_call` into a different failure.
3. **Speed.** A run of a DB-plus-ASGI scenario took about 54 ms, mostly per-run SQLite file and connection setup on Windows. A Hypothesis search plus shrink took one to two and a half minutes per bug.

## Decision

- **Failure signature** = (kind, invariant or exception type). Each signature gets its own exception class (created once and cached), so Hypothesis keeps distinct failures apart and shrinks each one separately. The search records every failing run by signature. The result is the smallest run with the **signature of the first failure found**. It is then **verified**: it is replayed from its recorded choices, and it must give the same signature and the same trace hash before it is saved.
- **Overrun:** `HypothesisChoices` catches `StopTest` and answers 0 (the benign option) for the rest of the run. `Sim.run` re-raises the `StopTest` at the end, so Hypothesis discards the example cleanly as an overrun.
- **Settings:** no deadline, health checks relaxed for slow examples, the explain phase off (it reruns examples under tracing), no example database unless asked, and `derandomize` available for CI. Hypothesis output is captured, and faultbed prints its own summary.
- **Shrink metric:** besides the raw choice count (largely fixed by the program's structure: every statement draws a latency), faultbed reports **decisions**, the choices that deviate from the benign default (value ≠ 0). This matches the brief's example output ("shrunk 61 fault decisions -> 3"). Both numbers are published.
- **Artifacts** go to `.faultbed/failures/<test>-<hash8>.json` and `.html`.
- **No typer, no jinja2.** The brief lists them as optional extras for the CLI and the report. faultbed keeps an argparse CLI and a standard-library HTML report (one self-contained file with inline CSS and SVG). `pip install faultbed` then gives the full CLI and reports with zero extra dependencies, and there are fewer moving parts. This is a deliberate deviation.
- **DB performance (an addendum to ADR-0005):** one SQLite file per OS process, emptied between runs (`SQLITE_DBCONFIG_RESET_DATABASE` + `VACUUM`), and a pool of idle connections that are rolled back, scrubbed of temp objects and pragmas, and invalidated by moving the schema cookie past every earlier value. A run dropped from 54 ms to about 14 ms. Regression tests check that schemas, temp tables and pragmas never leak between runs, and `check_determinism` checks the rest.

## Consequences

- An example that overruns is reported by Hypothesis as invalid, not as a pass or a failure. Very long scenarios should bound their virtual time.
- The first failure's signature decides what is shrunk. If Hypothesis meets a second, different bug, that bug is reported separately and is not merged.
- The brief's optional extras `seedbed[report]` and `seedbed[cli]` do not exist. If a richer report is needed later, jinja2 can be added behind an extra without changing the artifact format.
