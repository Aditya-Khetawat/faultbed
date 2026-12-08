"""Loading the planted bugs (examples/planted_bugs) for the benchmarks."""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PLANTED = ROOT / "examples" / "planted_bugs"
RESULTS = ROOT / "bench" / "results"


def load(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@dataclass
class Planted:
    name: str
    config: Any
    buggy: Any  # main(sim) for the buggy version
    fixed: Any  # main(sim) for the fixed version


def planted_bugs() -> list[Planted]:
    bugs = []
    for bug_dir in sorted(
        p for p in PLANTED.iterdir() if p.is_dir() and not p.name.startswith("_")
    ):
        bug = bug_dir.name
        scenario = load(bug_dir / "scenario.py", f"bench_{bug}_scenario")
        buggy = load(bug_dir / "buggy.py", f"bench_{bug}_buggy")
        fixed = load(bug_dir / "fixed.py", f"bench_{bug}_fixed")
        bugs.append(
            Planted(bug, scenario.CONFIG, scenario.make_main(buggy), scenario.make_main(fixed))
        )
    return bugs
