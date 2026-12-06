"""Planted-bug suite (brief §8): every buggy version is found by a seed sweep within the
default budget, and every fixed version passes the full budget (the false-positive check).
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

from faultbed import sweep

ROOT = Path(__file__).resolve().parents[2] / "examples" / "planted_bugs"
BUGS = sorted(p.name for p in ROOT.iterdir() if p.is_dir() and not p.name.startswith("_"))
#: Seeds a buggy version may take to fail.
FIND_BUDGET = 200
#: Seeds a fixed version must survive (the full search budget).
FULL_BUDGET = 500


def load(bug: str, name: str) -> ModuleType:
    path = ROOT / bug / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"planted_{bug}_{name}", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_suite_has_bugs_1_to_10() -> None:
    assert (
        sorted(
            [
                "agent_tool_reexecuted_on_resume",
                "crash_after_external_call",
                "double_charge_duplicate_webhook",
                "lock_leak_on_cancel",
                "lost_update_counter",
                "missing_outbox",
                "out_of_order_subscription",
                "oversell_inventory",
                "queue_visibility_timeout_double_work",
                "retry_without_idempotency_key",
            ]
        )
        == BUGS
    )
    for bug in BUGS:
        assert (ROOT / bug / "README.md").exists(), f"{bug} has no README"


@pytest.mark.parametrize("bug", BUGS)
def test_buggy_version_is_found(bug: str) -> None:
    scenario = load(bug, "scenario")
    result = sweep(
        scenario.make_main(load(bug, "buggy")), seeds=FIND_BUDGET, config=scenario.CONFIG
    )
    assert result.found, f"{bug}: not found within {FIND_BUDGET} seeds"
    failure = result.first_failure.failure  # type: ignore[union-attr]
    assert failure is not None
    assert failure.kind in ("invariant", "exception", "liveness"), failure


@pytest.mark.parametrize("bug", BUGS)
def test_fixed_version_passes_quick(bug: str) -> None:
    scenario = load(bug, "scenario")
    result = sweep(scenario.make_main(load(bug, "fixed")), seeds=100, config=scenario.CONFIG)
    assert not result.found, (
        f"{bug}: false positive at seed {result.failing_seed}: "
        f"{result.first_failure.failure if result.first_failure else None}"
    )


@pytest.mark.slow
@pytest.mark.parametrize("bug", BUGS)
def test_fixed_version_passes_full_budget(bug: str) -> None:
    scenario = load(bug, "scenario")
    result = sweep(
        scenario.make_main(load(bug, "fixed")),
        seeds=range(100, FULL_BUDGET),
        config=scenario.CONFIG,
    )
    assert not result.found, (
        f"{bug}: false positive at seed {result.failing_seed}: "
        f"{result.first_failure.failure if result.first_failure else None}"
    )


@pytest.mark.parametrize("bug", BUGS)
def test_found_failure_replays_exactly(bug: str) -> None:
    from faultbed import Sim

    scenario = load(bug, "scenario")
    main = scenario.make_main(load(bug, "buggy"))
    result = sweep(main, seeds=FIND_BUDGET, config=scenario.CONFIG).first_failure
    assert result is not None
    again = Sim.replay_choices(result.choices, main, scenario.CONFIG)
    assert again.trace_hash == result.trace_hash
    assert result.failure is not None
    assert result.failure.same_as(again.failure)
