"""Shrink measurements for the planted bugs (M3 acceptance; brief §8 metrics).

For every planted bug: a derandomized Hypothesis search, the first failing example as found
and the shrunk, verified example, measured as decisions (choices that deviate from the
benign default, ADR-0006) and as total choices. Every saved artifact is then replayed.

    uv run python bench/shrink.py            # writes bench/results/shrink.json
"""

from __future__ import annotations

import importlib.util
import json
import platform
import statistics
import sys
import tempfile
from pathlib import Path
from types import ModuleType

from faultbed import ReplayArtifact, replay
from faultbed.search import decisions, search

ROOT = Path(__file__).resolve().parents[1]
PLANTED = ROOT / "examples" / "planted_bugs"
OUT = ROOT / "bench" / "results" / "shrink.json"


def load(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def reduction(before: int, after: int) -> float | None:
    return None if before == 0 else 1 - after / before


def main(max_examples: int = 300) -> dict[str, object]:
    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        for bug_dir in sorted(
            p for p in PLANTED.iterdir() if p.is_dir() and not p.name.startswith("_")
        ):
            bug = bug_dir.name
            scenario = load(bug_dir / "scenario.py", f"{bug}_scenario")
            buggy = load(bug_dir / "buggy.py", f"{bug}_buggy")
            main_fn = scenario.make_main(buggy)
            r = search(
                main_fn,
                config=scenario.CONFIG,
                max_examples=max_examples,
                derandomize=True,
                test_id=bug,
                save_dir=Path(tmp),
            )
            row: dict[str, object] = {
                "bug": bug,
                "found": r.found,
                "examples": r.examples,
                "wall_seconds": round(r.wall_seconds, 2),
            }
            if r.found and r.first is not None and r.shrunk is not None and r.artifact_path:
                replayed = replay(ReplayArtifact.load(r.artifact_path), main_fn)
                assert r.shrunk.failure is not None
                row.update(
                    first_example=r.first_example,
                    time_to_first=round(r.time_to_first or 0, 3),
                    decisions_before=decisions(r.first.choices),
                    decisions_after=decisions(r.shrunk.choices),
                    choices_before=len(r.first.choices),
                    choices_after=len(r.shrunk.choices),
                    verified=r.verified,
                    replays_same_failure=r.shrunk.failure.same_as(replayed.failure),
                    failure=f"{r.shrunk.failure.kind}:"
                    f"{r.shrunk.failure.invariant or r.shrunk.failure.exception_type}",
                    shrunk_decisions=[
                        f"{c.kind}={c.value}/{c.n}" for c in r.shrunk.choices if c.value
                    ],
                )
            rows.append(row)
            print(json.dumps(row), file=sys.stderr)
    dec = [
        x
        for row in rows
        if (x := reduction(int(row.get("decisions_before", 0)), int(row.get("decisions_after", 0))))
        is not None
    ]
    cho = [
        x
        for row in rows
        if (x := reduction(int(row.get("choices_before", 0)), int(row.get("choices_after", 0))))
        is not None
    ]
    result = {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "max_examples": max_examples,
        "bugs": rows,
        "median_decision_reduction": round(statistics.median(dec), 3) if dec else None,
        "median_choice_reduction": round(statistics.median(cho), 3) if cho else None,
        "bugs_with_zero_decisions_at_first_failure": sum(
            1 for row in rows if row.get("decisions_before") == 0
        ),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    return result


if __name__ == "__main__":
    summary = main()
    print(json.dumps({k: v for k, v in summary.items() if k != "bugs"}, indent=1))
