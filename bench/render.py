"""Generate docs/benchmarks.md from the committed JSON in bench/results/.

uv run python bench/render.py
"""

from __future__ import annotations

import json
import statistics
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "bench" / "results"
OUT = ROOT / "docs" / "benchmarks.md"


def load(name: str) -> dict[str, Any]:
    return json.loads((RESULTS / f"{name}.json").read_text(encoding="utf-8"))


def pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:.1f}%"


def secs(x: float | None) -> str:
    if x is None:
        return "n/a"
    return f"{x * 1000:.0f} ms" if x < 1 else f"{x:.1f} s"


def num(x: float) -> str:
    return f"{x:,.0f}"


def table(header: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(lines)


def speedup(row: dict[str, Any], variant: str, budget: float) -> tuple[float | None, bool]:
    """(ratio, is_lower_bound). Not found by the baseline: budget / ours, a lower bound."""
    ours = row["search_median_time_to_first"]
    base = next(b for b in row["baseline"] if b["variant"] == variant)
    if ours is None:
        return None, False
    ours = max(ours, 1e-3)
    if base["found"]:
        return base["time_to_first"] / ours, False
    return budget / ours, True


def fmt_ratio(r: tuple[float | None, bool]) -> str:
    value, lower = r
    if value is None:
        return "n/a"
    return f"≥ {value:,.0f}×" if lower else f"{value:,.1f}×"


def median_ratio(rows: list[dict[str, Any]], variant: str, budget: float) -> tuple[str, float]:
    ratios = [speedup(r, variant, budget) for r in rows]
    values = sorted((v, lb) for v, lb in ratios if v is not None)
    if not values:
        return "n/a", 0.0
    mid = statistics.median(v for v, _ in values)
    # The median is a lower bound if any ratio at or below it is one.
    lower = any(lb for v, lb in values if v <= mid)
    return (f"≥ {mid:,.0f}×" if lower else f"{mid:,.1f}×"), mid


def baseline_cell(b: dict[str, Any]) -> str:
    if b["found"]:
        return f"{secs(b['time_to_first'])} ({b['runs']} run{'s' if b['runs'] != 1 else ''})"
    runs = b["runs"]
    return f"not found in {b['budget_seconds']:.0f} s ({runs} run{'s' if runs != 1 else ''})"


def main() -> None:
    det = load("determinism")
    thr = load("throughput")
    dete = load("detection")
    rep = load("replay")
    shr = load("shrink")
    budget = dete["baseline_budget_seconds"]
    n_bugs = len(dete["bugs"])
    searches = dete["searches_per_bug"]

    naive_med, naive_val = median_ratio(dete["bugs"], "naive", budget)
    faults_med, faults_val = median_ratio(dete["bugs"], "naive+faults", budget)
    tvh = thr["ten_virtual_hours"]
    speedups = [r["virtual_speedup"] for r in thr["bugs"]]

    summary = table(
        ["Metric", "Target", "Measured", "Met"],
        [
            [
                "Determinism",
                "100% identical trace hashes across 10,000 reruns",
                f"{num(det['total_reruns'])} reruns over {len(det['targets'])} programs: "
                + ("all identical" if det["all_identical"] else "**differences found**"),
                "yes" if det["all_identical"] else "**no**",
            ],
            [
                "Planted bugs found within the default budget",
                "10 / 10",
                f"{dete['found_by_search']} / {n_bugs} by every one of {searches} searches "
                f"({dete['default_examples']} examples each); {dete['found_by_sweep']} / "
                f"{n_bugs} by a {dete['default_examples']}-seed sweep",
                "yes" if dete["found_by_search"] == n_bugs else "**no**",
            ],
            [
                "False positives on `fixed/` versions",
                "0",
                f"{thr['false_positives']} in {num(thr['fixed_runs'])} seeded runs and "
                f"{num(thr['fixed_search_examples'])} search examples",
                "yes" if thr["false_positives"] == 0 else "**no**",
            ],
            [
                "Time to first failure vs the naive baseline",
                "≥ 10× faster on the median planted bug",
                f"median {naive_med} (naive), {faults_med} (naive + faults)",
                "yes" if min(naive_val, faults_val) >= 10 else "**no**",
            ],
            [
                "Shrinking",
                "≥ 90% median reduction in choice count",
                f"{pct(shr['median_decision_reduction'])} median reduction in decisions "
                f"(choices that differ from the default); {pct(shr['median_choice_reduction'])} "
                "in raw choices",
                "partly: yes for decisions, **no** for raw choices (see below)"
                if (shr["median_decision_reduction"] or 0) >= 0.9
                else "**no**",
            ],
            [
                "Virtual-time speed-up",
                "simulated hours in seconds; publish the ratio",
                f"10 virtual hours in {tvh['wall_seconds']} s ({num(tvh['speedup'])}×); "
                f"planted scenarios {num(min(speedups))}× to {num(max(speedups))}×",
                "yes",
            ],
            [
                "Replay",
                "every saved artifact reproduces its failure exactly",
                f"{sum(1 for r in rep['bugs'] if r.get('reproduced_exactly'))} / "
                f"{sum(1 for r in rep['bugs'] if 'overhead' in r)} artifacts, "
                f"{rep['repeats']} replays each; median overhead {pct(rep['median_overhead'])}",
                "yes" if rep["all_reproduced_exactly"] else "**no**",
            ],
        ],
    )

    detection = table(
        [
            "Planted bug",
            "Searches finding it",
            "Median time to first failure",
            "Sweep: seeds to first",
            "Naive baseline",
            "Naive + faults",
            "Speed-up (naive)",
            "Speed-up (+ faults)",
        ],
        [
            [
                f"`{r['bug']}`",
                f"{r['search_found']} / {searches}",
                secs(r["search_median_time_to_first"]),
                str(r["sweep"]["seeds_to_first"] or "not found"),
                baseline_cell(r["baseline"][0]),
                baseline_cell(r["baseline"][1]),
                fmt_ratio(speedup(r, "naive", budget)),
                fmt_ratio(speedup(r, "naive+faults", budget)),
            ]
            for r in dete["bugs"]
        ],
    )

    shrink = table(
        ["Planted bug", "Decisions: first → shrunk", "Choices: first → shrunk", "Shrunk to"],
        [
            [
                f"`{r['bug']}`",
                f"{r['decisions_before']} → {r['decisions_after']}",
                f"{r['choices_before']} → {r['choices_after']}",
                ", ".join(f"`{d}`" for d in r["shrunk_decisions"]) or "the default run",
            ]
            for r in shr["bugs"]
            if r.get("found")
        ],
    )

    throughput = table(
        [
            "Fixed version",
            "Loop steps / s",
            "Runs / min",
            "Search examples / min",
            "Virtual s per wall s",
            "Failures",
        ],
        [
            [
                f"`{r['bug']}`",
                num(r["steps_per_second"]),
                num(r["runs_per_minute"]),
                num(r["search_examples_per_minute"] or 0),
                num(r["virtual_speedup"]),
                str(len(r["seed_failures"]) + r["search_failures"]),
            ]
            for r in thr["bugs"]
        ],
    )

    replay = table(
        ["Planted bug", "Choices", "Seeded run", "Replay", "Overhead", "Exact"],
        [
            [
                f"`{r['bug']}`",
                str(r["choices"]),
                f"{r['run_ms']:.1f} ms",
                f"{r['replay_ms']:.1f} ms",
                pct(r["overhead"]),
                "yes" if r["reproduced_exactly"] else "**no**",
            ]
            for r in rep["bugs"]
            if "overhead" in r
        ],
    )

    determinism = table(
        ["Program", "Seed", "Reruns", "Distinct trace hashes"],
        [
            [f"`{t['target']}`", str(t["seed"]), num(t["reruns"]), str(t["distinct_hashes"])]
            for t in det["targets"]
        ],
    )

    naive_found = [r["bug"] for r in dete["bugs"] if r["baseline"][0]["found"]]
    slower = [
        r["bug"]
        for r in dete["bugs"]
        for v, lb in [speedup(r, "naive", budget)]
        if v is not None and not lb and v < 10
    ]

    slower_note = (
        "Bugs where faultbed was less than 10× faster than the naive baseline: "
        + ", ".join(f"`{b}`" for b in slower)
        + "."
        if slower
        else "faultbed was at least 10× faster on every bug the naive baseline found."
    )
    seeds = thr["bugs"][0]["seeds"]
    no_run = [r["bug"] for r in dete["bugs"] if any(b["runs"] == 0 for b in r["baseline"])]
    no_run_note = (
        "For "
        + ", ".join(f"`{b}`" for b in no_run)
        + f", at most one baseline run finished within {budget:.0f} s: a run waits out, in "
        "real time, delays that faultbed covers in virtual time (a 30 s visibility "
        "timeout, jobs of up to 8 s each)."
        if no_run
        else "Every baseline variant completed at least one run within the budget."
    )
    doc = f"""# Benchmarks

*Generated by `bench/render.py` from `bench/results/*.json`. Do not edit by hand.* To reproduce:

```
uv run python bench/run_bench.py     # determinism, throughput, detection, replay
uv run python bench/shrink.py
uv run python bench/render.py
```

Measured with faultbed {dete["faultbed"]} on Python {dete["python"]}, {dete["platform"]} \
({dete["processor"]}), {dete["date"]}. One laptop, one run: the timing numbers move by tens of \
percent between runs; the counts (found or not, false positives, identical hashes) do not. \
How the baseline works, and why it is not asyncio's own loop, is in \
[ADR-0010](adr/0010-benchmark-method-and-baseline.md).

## Against the targets

{summary}

## Finding the planted bugs

Each of the ten [planted bugs](../examples/planted_bugs/) is a small service with a classic \
timing bug. faultbed runs `search()` with `@sim_test`'s default budget of \
{dete["default_examples"]} examples, with {searches} different Hypothesis seeds, plus a plain seed \
sweep. Time to first failure is wall time to the first failing example, before shrinking.

The **naive baseline** runs the same scenario as a stress test would: real waits (virtual time \
held to the wall clock) and unseeded randomness, repeated until a run fails or \
{budget:.0f} s pass. `naive` has latency jitter only. `naive + faults` also draws the \
scenario's crashes, duplicates and reorderings at random, which no plain stress test does. \
"≥ N×" means the baseline found nothing within the budget, so the ratio is at least that.

{detection}

What this shows, including where faultbed's advantage is small:

- The naive baseline found {len(naive_found)} of {n_bugs} bugs within {budget:.0f} s\
{(": " + ", ".join(f"`{b}`" for b in naive_found)) if naive_found else ""}. \
These are the races that happen on almost every run with plain concurrency; a stress test \
finds them too, and faultbed's edge there is speed, the replay artifact and the shrunk \
explanation, not reach.
- {slower_note}
- {no_run_note}
- Bugs that need a crash, a duplicate delivery or a reordering are out of reach of a plain \
stress test. With faults drawn at random, the baseline's limit is real time: one run of a \
scenario with retries, backoff or a 30 s visibility timeout takes seconds to minutes of wall time.

## Shrinking

`bench/shrink.py`: a derandomized search for each bug; the first failing example as found, \
then the shrunk and verified one. A *decision* is a choice that differs from its benign \
default (the first value: no fault, the smallest latency); the shrinker removes decisions. \
The number of raw choices stays about the same, and sometimes \
grows, because a run with fewer faults still makes its timing choices and may run longer \
(ADR-0006). The [design goal](design-goals.md) is stated in choice count; \
faultbed meets it for decisions, which is what a reader of the artifact has to understand, and \
not for raw choices.

{shrink}

## Throughput, virtual time and false positives

Each fixed version over {seeds} seeds and three {dete["default_examples"]}-example \
searches. A loop step is one iteration of the event loop. No fixed version failed.

{throughput}

Ten virtual hours of heartbeats (four `asyncio.sleep` loops, 43,000 sleeps), through \
`simulate()` with every determinism patch and the full trace: \
{tvh["wall_seconds"]} s of wall time, {num(tvh["speedup"])}× faster than real time.

## Replay

For each bug, the first failing seed of a sweep is saved as an artifact (through JSON) and \
replayed {rep["repeats"]} times, interleaved with seeded runs of the same seed. Every replay \
reproduced the trace hash and the failure exactly. The overhead is small and noisy: a replay \
checks each choice against the recording.

{replay}

## Determinism

The same seed, rerun in one process; every run's trace hash compared. CI also runs \
`faultbed check-determinism` 10,000 times on each of the two examples, and compares the toy \
program's hash across five fresh processes with different `PYTHONHASHSEED`s.

{determinism}
"""
    OUT.write_text(doc, encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
