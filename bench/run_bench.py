"""faultbed benchmarks (brief §10): writes bench/results/<section>.json.

    uv run python bench/run_bench.py                    # every section
    uv run python bench/run_bench.py detection --budget 60
    uv run python bench/render.py                       # docs/benchmarks.md from results

Sections:

* ``determinism``: the same seed rerun; every trace hash must be identical.
* ``throughput``: every fixed planted version over a seed sweep. Loop steps per second, runs
  and search examples per minute, the virtual-time speed-up, and the false-positive check
  (no fixed version may fail).
* ``detection``: every buggy version. Seed sweep and Hypothesis search (the default budget of
  200 examples) against the naive baseline (``bench/baseline_naive.py``, ADR-0010).
* ``replay``: replaying a failing run's artifact against running the seed again.

Shrinking is measured by ``bench/shrink.py`` (``bench/results/shrink.json``).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _planted import RESULTS, ROOT, load, planted_bugs
from baseline_naive import run_baseline

from faultbed import ReplayArtifact, Sim, SimConfig, replay, simulate, sweep
from faultbed.core.choices import SeededChoices
from faultbed.search import search

#: Examples per search: ``@sim_test``'s default budget.
DEFAULT_EXAMPLES = 200


def meta() -> dict[str, Any]:
    import faultbed

    return {
        "faultbed": faultbed.__version__,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "processor": platform.processor() or platform.machine(),
        "date": time.strftime("%Y-%m-%d"),
    }


def write(section: str, data: dict[str, Any]) -> None:
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"{section}.json"
    path.write_text(json.dumps({**meta(), **data}, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {path.relative_to(ROOT)}", file=sys.stderr)


def log(row: dict[str, Any]) -> None:
    print(json.dumps(row), file=sys.stderr, flush=True)


# -- determinism -----------------------------------------------------------------------------


def determinism(reruns_examples: int, reruns_planted: int) -> None:
    targets: list[tuple[str, Any, SimConfig | None, int, int]] = [
        ("toy", load(ROOT / "examples/toy/toy_program.py", "bench_toy").main, None, 0, 0),
        (
            "crashy_worker",
            load(ROOT / "examples/crashy_worker/crashy_worker.py", "bench_crashy").main,
            None,
            3,
            0,
        ),
    ]
    targets = [(n, m, c, s, reruns_examples) for n, m, c, s, _ in targets]
    targets += [(f"{b.name} (buggy)", b.buggy, b.config, 0, reruns_planted) for b in planted_bugs()]
    rows = []
    for name, main, config, seed, reruns in targets:
        start = time.perf_counter()
        hashes = {simulate(main, seed=seed, config=config).trace_hash for _ in range(reruns)}
        row = {
            "target": name,
            "seed": seed,
            "reruns": reruns,
            "distinct_hashes": len(hashes),
            "seconds": round(time.perf_counter() - start, 2),
        }
        log(row)
        rows.append(row)
    write(
        "determinism",
        {
            "targets": rows,
            "total_reruns": sum(r["reruns"] for r in rows),
            "all_identical": all(r["distinct_hashes"] == 1 for r in rows),
        },
    )


# -- throughput, virtual-time speed-up and false positives ----------------------------------


def throughput(seeds: int, searches: int) -> None:
    rows = []
    for bug in planted_bugs():
        steps = events = 0
        virtual = 0.0
        failures = []
        start = time.perf_counter()
        for seed in range(seeds):
            sim = Sim(SeededChoices(seed), bug.config)
            result = sim.run(bug.fixed)
            steps += sim.loop._iterations
            events += len(result.trace.events)
            virtual += result.virtual_time
            if result.failure is not None:
                failures.append(seed)
        wall = time.perf_counter() - start
        search_rows = []
        with tempfile.TemporaryDirectory() as tmp:
            for i in range(searches):
                r = search(
                    bug.fixed,
                    config=bug.config,
                    max_examples=DEFAULT_EXAMPLES,
                    seed=i,
                    test_id=f"{bug.name}_fixed",
                    save_dir=Path(tmp),
                )
                search_rows.append(
                    {
                        "seed": i,
                        "examples": r.examples,
                        "seconds": round(r.wall_seconds, 2),
                        "found": r.found,
                    }
                )
        search_examples = sum(s["examples"] for s in search_rows)
        search_seconds = sum(s["seconds"] for s in search_rows)
        row = {
            "bug": bug.name,
            "seeds": seeds,
            "seed_failures": failures[:10],
            "search_failures": sum(1 for s in search_rows if s["found"]),
            "searches": search_rows,
            "wall_seconds": round(wall, 2),
            "virtual_seconds": round(virtual, 1),
            "steps_per_second": round(steps / wall),
            "events_per_second": round(events / wall),
            "runs_per_minute": round(seeds / wall * 60),
            "search_examples_per_minute": round(search_examples / search_seconds * 60)
            if search_seconds
            else None,
            "virtual_speedup": round(virtual / wall, 1),
        }
        log(row)
        rows.append(row)
    write(
        "throughput",
        {
            "bugs": rows,
            "false_positives": sum(len(r["seed_failures"]) + r["search_failures"] for r in rows),
            "fixed_runs": seeds * len(rows),
            "fixed_search_examples": sum(s["examples"] for r in rows for s in r["searches"]),
            "median_steps_per_second": statistics.median(r["steps_per_second"] for r in rows),
            "median_runs_per_minute": statistics.median(r["runs_per_minute"] for r in rows),
            "median_search_examples_per_minute": statistics.median(
                r["search_examples_per_minute"] for r in rows if r["search_examples_per_minute"]
            ),
            "total_virtual_seconds": round(sum(r["virtual_seconds"] for r in rows), 1),
            "total_wall_seconds": round(sum(r["wall_seconds"] for r in rows), 2),
            "ten_virtual_hours": ten_virtual_hours(),
        },
    )


def ten_virtual_hours() -> dict[str, float]:
    """The M0 measurement: 10 virtual hours of heartbeats (43,000 sleeps)."""
    hours = 10 * 3600

    async def heartbeat(period: float) -> int:
        beats = 0
        while asyncio.get_running_loop().time() < hours:
            await asyncio.sleep(period)
            beats += 1
        return beats

    async def main(sim: Sim) -> list[int]:
        return list(await asyncio.gather(heartbeat(1), heartbeat(7), heartbeat(60), heartbeat(300)))

    start = time.perf_counter()
    result = simulate(main)
    wall = time.perf_counter() - start
    assert result.ok, result.failure
    return {
        "virtual_seconds": result.virtual_time,
        "wall_seconds": round(wall, 3),
        "speedup": round(result.virtual_time / wall),
    }


# -- detection vs the naive baseline ---------------------------------------------------------


def detection(searches: int, budget: float, sweep_seeds: int) -> None:
    rows = []
    for bug in planted_bugs():
        sw = sweep(bug.buggy, seeds=sweep_seeds, config=bug.config)
        search_rows = []
        with tempfile.TemporaryDirectory() as tmp:
            for i in range(searches):
                r = search(
                    bug.buggy,
                    config=bug.config,
                    max_examples=DEFAULT_EXAMPLES,
                    seed=i,
                    test_id=bug.name,
                    save_dir=Path(tmp),
                    shrink_seconds=2.0,
                )
                search_rows.append(
                    {
                        "seed": i,
                        "found": r.found,
                        "first_example": r.first_example,
                        "time_to_first": round(r.time_to_first, 3)
                        if r.found and r.time_to_first is not None
                        else None,
                    }
                )
        times = [s["time_to_first"] for s in search_rows if s["time_to_first"] is not None]
        row: dict[str, Any] = {
            "bug": bug.name,
            "sweep": {
                "found": sw.found,
                "seeds_to_first": sw.runs if sw.found else None,
                "seconds": round(sw.wall_seconds, 3),
            },
            "search": search_rows,
            "search_found": sum(1 for s in search_rows if s["found"]),
            "search_median_time_to_first": round(statistics.median(times), 3) if times else None,
            "baseline": [
                run_baseline(bug.buggy, bug.config, variant=v, budget=budget)
                for v in ("naive", "naive+faults")
            ],
        }
        log(row)
        rows.append(row)

    def ratio(row: dict[str, Any], variant: str) -> float | None:
        base = next(b for b in row["baseline"] if b["variant"] == variant)
        ours = row["search_median_time_to_first"]
        if ours is None or not base["found"]:
            return None
        return round(base["time_to_first"] / max(ours, 1e-3), 1)

    for row in rows:
        row["speedup_vs_naive"] = ratio(row, "naive")
        row["speedup_vs_naive_faults"] = ratio(row, "naive+faults")
    write(
        "detection",
        {
            "default_examples": DEFAULT_EXAMPLES,
            "searches_per_bug": searches,
            "baseline_budget_seconds": budget,
            "bugs": rows,
            "found_by_search": sum(1 for r in rows if r["search_found"] == searches),
            "found_by_sweep": sum(1 for r in rows if r["sweep"]["found"]),
            "found_by_naive": sum(1 for r in rows if r["baseline"][0]["found"]),
            "found_by_naive_faults": sum(1 for r in rows if r["baseline"][1]["found"]),
        },
    )


# -- replay overhead -------------------------------------------------------------------------


def replay_overhead(repeats: int) -> None:
    rows = []
    for bug in planted_bugs():
        sw = sweep(bug.buggy, seeds=500, config=bug.config)
        if sw.first_failure is None or sw.failing_seed is None:
            rows.append({"bug": bug.name, "skipped": "no failing seed in 500"})
            continue
        artifact = ReplayArtifact.from_json(sw.first_failure.to_artifact(bug.name).to_json())
        # Interleaved, medians: a seeded run and a replay of the same run take turns.
        runs: list[float] = []
        replays: list[float] = []
        same = True
        for _ in range(repeats):
            start = time.perf_counter()
            simulate(bug.buggy, seed=sw.failing_seed, config=bug.config)
            runs.append(time.perf_counter() - start)
            start = time.perf_counter()
            r = replay(artifact, bug.buggy)
            replays.append(time.perf_counter() - start)
            assert r.failure is not None
            same &= r.trace_hash == artifact.trace_hash and r.failure.same_as(artifact.failure)
        run, rep = statistics.median(runs), statistics.median(replays)
        row = {
            "bug": bug.name,
            "seed": sw.failing_seed,
            "choices": len(artifact.choices),
            "run_ms": round(run * 1000, 2),
            "replay_ms": round(rep * 1000, 2),
            "overhead": round(rep / run - 1, 3),
            "reproduced_exactly": same,
        }
        log(row)
        rows.append(row)
    measured = [r for r in rows if "overhead" in r]
    write(
        "replay",
        {
            "repeats": repeats,
            "bugs": rows,
            "all_reproduced_exactly": all(r["reproduced_exactly"] for r in measured),
            "median_overhead": round(statistics.median(r["overhead"] for r in measured), 3),
        },
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "sections", nargs="*", default=["determinism", "throughput", "detection", "replay"]
    )
    parser.add_argument("--reruns", type=int, default=10_000, help="determinism: examples")
    parser.add_argument("--reruns-planted", type=int, default=1_000)
    parser.add_argument("--seeds", type=int, default=500, help="throughput: fixed-version seeds")
    parser.add_argument("--searches", type=int, default=5, help="searches per planted bug")
    parser.add_argument("--budget", type=float, default=60.0, help="baseline seconds per bug")
    parser.add_argument("--repeats", type=int, default=20, help="replay: timing repeats")
    args = parser.parse_args()
    for section in args.sections:
        if section == "determinism":
            determinism(args.reruns, args.reruns_planted)
        elif section == "throughput":
            throughput(args.seeds, 3)
        elif section == "detection":
            detection(args.searches, args.budget, sweep_seeds=DEFAULT_EXAMPLES)
        elif section == "replay":
            replay_overhead(args.repeats)
        else:
            raise SystemExit(f"unknown section {section!r}")


if __name__ == "__main__":
    main()
