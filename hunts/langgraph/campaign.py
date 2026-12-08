"""Run the LangGraph campaign: seed sweeps plus Hypothesis searches over both harnesses."""

from __future__ import annotations

import collections
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import lg_agent
import lg_fanout

from faultbed import simulate
from faultbed.search import search

OUT = Path(__file__).resolve().parent / "results"


def run(module, name: str, seeds: int, searches: int, examples: int) -> dict:  # type: ignore[no-untyped-def]
    start = time.perf_counter()
    outcomes: collections.Counter[str] = collections.Counter()
    failures: dict[str, list[int]] = collections.defaultdict(list)
    for seed in range(seeds):
        r = simulate(module.main, seed=seed, config=module.CONFIG)
        if r.ok:
            outcomes[str(r.value)[:40]] += 1
        else:
            f = r.failure
            failures[f"{f.kind}:{f.invariant or f.exception_type}: {f.message[:200]}"].append(seed)
    report = {
        "harness": name,
        "seeds": seeds,
        "seconds": round(time.perf_counter() - start, 1),
        "outcome_kinds": len(outcomes),
        "failures": {k: v[:10] for k, v in failures.items()},
        "searches": [],
    }
    for i in range(searches):
        r = search(
            module.main,
            config=module.CONFIG,
            max_examples=examples,
            seed=i,
            test_id=f"{name}_search_{i}",
            save_dir=OUT,
        )
        report["searches"].append(
            {
                "examples": r.examples,
                "seconds": round(r.wall_seconds),
                "found": r.found,
                "summary": r.summary() if r.found else "",
            }
        )
        print(f"{name} search {i}: examples={r.examples} found={r.found}", flush=True)
    print(json.dumps(report, indent=1), flush=True)
    return report


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    reports = [
        run(lg_fanout, "langgraph_fanout", 2000, 2, 800),
        run(lg_agent, "langgraph_agent", 1500, 2, 600),
    ]
    (OUT / "campaign.json").write_text(json.dumps(reports, indent=1))
