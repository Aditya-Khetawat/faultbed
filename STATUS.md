# Status

## Current milestone: M0 (setup, prior-art check, event-loop spike): acceptance checks met

### Session 2026-12-05

**Done**
- Name check: `seedbed` is taken on PyPI, so the human chose **faultbed**, which is free on PyPI.
- Prior-art survey, in `docs/prior-art.md` with a summary table in the README. No tool combines goals 1–4. Generic asyncio DST is crowded (7+ alpha libraries in 2026), so the pitch is now application-level fault models, the LLM boundary, FIFO-only scheduling and Hypothesis. The human approved continuing.
- Repo: `uv` project (hatchling build), Apache-2.0, ruff, mypy (`--strict` on `faultbed.core`/`faultbed.runtime`), pre-commit (all hooks pass), GitHub Actions CI (lint and type-check; tests on 3.12/3.13 × Ubuntu/Windows; a determinism job). CI has not run yet because there is no GitHub remote.
- ADR-0001 (never reorder the ready queue).
- Spike, written tests first:
  - `faultbed.runtime.loop.SimEventLoop`: FIFO ready queue, a `(when, seq)` timer heap, virtual clock jumps, deadlock detection, inline `run_in_executor(None, ...)`, `UnsupportedInSimulation` for all network, subprocess, fd and signal methods, per-loop deterministic task names, async-generator hooks.
  - `faultbed.core.trace.Trace`: canonical JSON lines with an incremental BLAKE2b-256 hash.
  - Private asyncio usage is isolated in `runtime/_compat.py`, with one test per hook.
- Tests: 31 pass on Python 3.12.4 and 3.13.18 (Windows, local). They include a differential test showing the zero-delay callback order equals real asyncio's.

**M0 acceptance (measured locally on Windows, Python 3.12.4)**

| Criterion | Target | Measured |
|---|---|---|
| Toy-program trace hash over 1,000 runs | identical | 1 distinct hash in 1,000 runs (0.87 s total); also identical across processes with `PYTHONHASHSEED` 0/1/12345 |
| 10 virtual hours of sleeps | < 1 wall second | median 0.455 s over 5 runs (max 0.470 s): 4 concurrent heartbeat loops, about 72,000 loop iterations; a speed-up of about 79,000× |

The speed margin is about 2×. A slow CI runner could get close to the 1 s limit in `test_ten_virtual_hours_of_sleeps_take_under_one_wall_second`.

**Known gaps (to address in M1)**
- Task completion is traced by scanning live tasks after every iteration, which is O(live tasks) per step. That's fine for now; revisit when apps have thousands of tasks.
- No determinism patches yet (`time.time`, `datetime`, `random`, `uuid`, `os.urandom`, ...). Only `loop.time()` is virtual.
- No `ChoiceSource`, processes, replay artifact or `check-determinism` CLI yet.
- A deadlocked run leaves its main task pending, so asyncio prints "Task was destroyed but it is pending!" at garbage collection. Decide in M1 whether to cancel leftovers on close.
- On this machine, `uv python install 3.13` reports an error about a minor-version link, but the interpreter works.

**Next: M1** (deterministic runtime core): the three `ChoiceSource` implementations, determinism patches and forbidden-API guards, processes with crash/restart, replay artifacts, the full asyncio conformance suite (section 6 of the brief), and `check-determinism` with 10,000 runs.

**Open questions for the human**
- Should this be pushed to a GitHub repository (public or private) so that CI runs? Nothing has been pushed yet.
