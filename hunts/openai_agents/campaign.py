"""Run the openai-agents campaign: a seed sweep plus Hypothesis searches."""

from __future__ import annotations

import collections
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oa_harness as harness

from faultbed import simulate
from faultbed.search import search

OUT = Path(__file__).resolve().parent / "results"


def main(seeds: int = 3000, searches: int = 3, examples: int = 1000) -> None:
    OUT.mkdir(exist_ok=True)
    start = time.perf_counter()
    outcomes: collections.Counter[str] = collections.Counter()
    failures: dict[str, list[int]] = collections.defaultdict(list)
    for seed in range(seeds):
        r = simulate(harness.main, seed=seed, config=harness.CONFIG)
        if r.ok:
            outcomes[str(r.value).split(":")[0]] += 1
        else:
            f = r.failure
            assert f is not None
            failures[f"{f.kind}:{f.invariant or f.exception_type}: {f.message[:160]}"].append(seed)
    sweep = {
        "seeds": seeds,
        "seconds": round(time.perf_counter() - start, 1),
        "outcomes": dict(outcomes),
        "failures": {k: v[:10] for k, v in failures.items()},
    }
    print(json.dumps(sweep, indent=1), flush=True)
    found = []
    for i in range(searches):
        r = search(
            harness.main,
            config=harness.CONFIG,
            max_examples=examples,
            seed=i,
            test_id=f"openai_agents_search_{i}",
            save_dir=OUT,
        )
        print(
            f"search {i}: examples={r.examples} wall={r.wall_seconds:.0f}s found={r.found}",
            flush=True,
        )
        if r.found:
            print(r.summary(), flush=True)
            found.append(str(r.artifact_path))
    (OUT / "campaign.json").write_text(json.dumps({"sweep": sweep, "found": found}, indent=1))


if __name__ == "__main__":
    main()
