"""The refund agent example (M4 acceptance): offline replay with an identical trace hash,
and exploration with a ScriptedModel under crash faults. No API key, no network."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from faultbed import Sim, check_determinism, simulate
from faultbed.search import search

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "agent_refunds"


@pytest.fixture(scope="module")
def scenario():  # type: ignore[no-untyped-def]
    sys.path.insert(0, str(EXAMPLE))
    try:
        import scenario as module  # type: ignore[import-not-found]

        yield module
    finally:
        sys.path.remove(str(EXAMPLE))


EXPECTED = {"t-1": "Done: refund re_1 issued.", "t-2": "Done: refund re_2 issued."}


def test_cassette_replays_offline_in_strict_mode(scenario) -> None:  # type: ignore[no-untyped-def]
    result = simulate(scenario.replay_main)
    assert result.ok, result.failure
    assert result.value == EXPECTED
    hits = [e for e in result.trace.events if e["kind"] == "cassette.hit"]
    assert len(hits) == 4
    assert not [e for e in result.trace.events if e["kind"] == "cassette.miss"]


def test_offline_replay_has_an_identical_trace_hash_every_time(scenario) -> None:  # type: ignore[no-untyped-def]
    report = check_determinism(scenario.replay_main, runs=100, seed=0)
    assert report.ok, report
    assert report.distinct_hashes == 1


def test_exploring_the_correct_agent_finds_no_double_refund(scenario) -> None:  # type: ignore[no-untyped-def]
    result = search(
        scenario.explore_main,
        config=scenario.EXPLORE,
        max_examples=150,
        derandomize=True,
        save_dir=None,
    )
    assert not result.found, result.summary()


def test_the_committed_cassette_holds_no_secrets() -> None:
    text = (EXAMPLE / "cassettes" / "refunds.json").read_text(encoding="utf-8")
    doc = json.loads(text)
    for interaction in doc["interactions"]:
        assert set(interaction["response"]["headers"]) <= {"content-type"}
    assert "sk-" not in text
    assert "authorization" not in text.lower()


async def _unused(sim: Sim) -> None: ...
