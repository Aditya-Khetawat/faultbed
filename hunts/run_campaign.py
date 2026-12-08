"""Generic campaign runner: a seed sweep plus Hypothesis searches over one harness.

    python hunts/run_campaign.py hunts/pydantic_ai/pai_harness.py --seeds 3000 \\
        --searches 3 --examples 1000

The harness module must define ``main(sim)`` and ``CONFIG``. Results go to
``<harness folder>/results/<harness>-campaign.json``; any failing artifact is saved there.
"""

from __future__ import annotations

import argparse
import collections
import importlib.util
import json
import sys
import time
from pathlib import Path

from faultbed import simulate
from faultbed.search import search


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("harness")
    parser.add_argument("--seeds", type=int, default=3000)
    parser.add_argument("--searches", type=int, default=3)
    parser.add_argument("--examples", type=int, default=1000)
    args = parser.parse_args()

    path = Path(args.harness).resolve()
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[path.stem] = module
    spec.loader.exec_module(module)
    out = path.parent / "results"
    out.mkdir(exist_ok=True)

    start = time.perf_counter()
    outcomes: collections.Counter[str] = collections.Counter()
    failures: dict[str, list[int]] = collections.defaultdict(list)
    for seed in range(args.seeds):
        r = simulate(module.main, seed=seed, config=module.CONFIG)
        if r.ok:
            outcomes[str(r.value)[:40]] += 1
        else:
            f = r.failure
            assert f is not None
            failures[f"{f.kind}:{f.invariant or f.exception_type}: {f.message[:200]}"].append(seed)
    report: dict[str, object] = {
        "harness": path.stem,
        "seeds": args.seeds,
        "sweep_seconds": round(time.perf_counter() - start, 1),
        "outcomes": dict(outcomes.most_common(25)),
        "failures": {k: v[:10] for k, v in failures.items()},
        "searches": [],
    }
    print(json.dumps(report, indent=1), flush=True)
    for i in range(args.searches):
        r = search(
            module.main,
            config=module.CONFIG,
            max_examples=args.examples,
            seed=i,
            test_id=f"{path.stem}_search_{i}",
            save_dir=out,
        )
        entry = {
            "seed": i,
            "examples": r.examples,
            "seconds": round(r.wall_seconds),
            "found": r.found,
            "summary": r.summary() if r.found else "",
            "artifact": str(r.artifact_path) if r.artifact_path else None,
        }
        report["searches"].append(entry)  # type: ignore[attr-defined]
        print(json.dumps(entry, indent=1), flush=True)
    (out / f"{path.stem}-campaign.json").write_text(json.dumps(report, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
