"""Hypothesis search over the planted bugs: found, shrunk, verified and replayable (M3)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from faultbed import ReplayArtifact, replay
from faultbed.search import decisions, search

if TYPE_CHECKING:
    from types import ModuleType

ROOT = Path(__file__).resolve().parents[2] / "examples" / "planted_bugs"
BUGS = sorted(p.name for p in ROOT.iterdir() if p.is_dir() and not p.name.startswith("_"))


def load(bug: str, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"search_{bug}_{name}", ROOT / bug / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("bug", BUGS)
def test_search_finds_shrinks_verifies_and_replays(bug: str, tmp_path: Path) -> None:
    scenario = load(bug, "scenario")
    main = scenario.make_main(load(bug, "buggy"))
    result = search(
        main,
        config=scenario.CONFIG,
        max_examples=300,
        derandomize=True,
        test_id=bug,
        save_dir=tmp_path,
    )
    assert result.found, f"{bug}: not found in {result.examples} examples"
    assert result.verified
    assert result.first is not None
    assert result.shrunk is not None
    assert decisions(result.shrunk.choices) <= decisions(result.first.choices)
    assert result.artifact_path is not None
    assert result.report_path is not None
    assert result.report_path.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")
    replayed = replay(ReplayArtifact.load(result.artifact_path), main)
    assert result.shrunk.failure is not None
    assert result.shrunk.failure.same_as(replayed.failure)


@pytest.mark.parametrize("bug", BUGS)
def test_search_finds_nothing_in_fixed_versions(bug: str, tmp_path: Path) -> None:
    scenario = load(bug, "scenario")
    result = search(
        scenario.make_main(load(bug, "fixed")),
        config=scenario.CONFIG,
        max_examples=100,
        derandomize=True,
        test_id=bug,
        save_dir=tmp_path,
    )
    assert not result.found, result.summary()
