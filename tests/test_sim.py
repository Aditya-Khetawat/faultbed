"""The Sim facade: runs, failures, replay artifacts and determinism checks."""

from __future__ import annotations

import asyncio
import datetime as dt
import random
import time
import uuid
from typing import TYPE_CHECKING

import pytest

from faultbed import (
    LatencyDist,
    ReplayArtifact,
    ReplayMismatch,
    Sim,
    SimConfig,
    SimResult,
    check_determinism,
    replay,
    simulate,
)
from faultbed.core.choices import ReplayChoices
from faultbed.core.errors import ReplayDivergence

if TYPE_CHECKING:
    from pathlib import Path


async def busy(sim: Sim) -> dict[str, object]:
    """Uses every patched source of nondeterminism plus choices."""
    lat = LatencyDist.uniform(0.001, 0.1, steps=100)
    order: list[int] = []

    async def job(i: int) -> None:
        await asyncio.sleep(sim.choices.latency("job.latency", lat))
        order.append(i)
        sim.loop.record("app.job", i=i, id=str(uuid.uuid4()), r=random.random())

    await asyncio.gather(*(job(i) for i in range(8)))
    return {
        "order": order,
        "now": dt.datetime.now(dt.UTC).isoformat(),
        "time": time.time(),
        "monotonic": time.monotonic(),
    }


def test_same_seed_same_result_and_hash() -> None:
    a, b = simulate(busy, seed=3), simulate(busy, seed=3)
    assert a.ok
    assert b.ok
    assert a.value == b.value
    assert a.trace_hash == b.trace_hash
    assert a.value["now"] == dt.datetime.fromtimestamp(a.value["time"], dt.UTC).isoformat()  # type: ignore[index, arg-type]


def test_different_seeds_explore_different_orders() -> None:
    orders = {tuple(simulate(busy, seed=s).value["order"]) for s in range(20)}  # type: ignore[index]
    assert len(orders) > 5


def test_choices_are_traced() -> None:
    result = simulate(busy, seed=1)
    traced = [e for e in result.trace.events if e["kind"] == "choice"]
    assert [(e["choice_kind"], e["n"], e["value"]) for e in traced] == [
        (c.kind, c.n, c.value) for c in result.choices
    ]
    assert result.choices[0].kind == "sim.seed"


def test_failure_records_time_position_and_message() -> None:
    async def main(sim: Sim) -> None:
        await asyncio.sleep(12.4)
        assert sim.now < 10, "too late"

    result = simulate(main)
    assert not result.ok
    f = result.failure
    assert f is not None
    assert (f.kind, f.exception_type, f.virtual_time) == ("exception", "AssertionError", 12.4)
    assert "too late" in f.message
    assert 0 < f.trace_position <= len(result.trace)


def test_deadlock_is_a_failure() -> None:
    async def main(sim: Sim) -> None:
        await asyncio.Event().wait()

    result = simulate(main)
    assert result.failure is not None
    assert result.failure.kind == "deadlock"


def test_replay_reproduces_the_trace_exactly() -> None:
    original = simulate(busy, seed=9)
    again = Sim.replay_choices(original.choices, busy)
    assert again.trace_hash == original.trace_hash
    assert list(again.trace.lines()) == list(original.trace.lines())


def test_artifact_round_trip_and_replay(tmp_path: Path) -> None:
    async def main(sim: Sim) -> None:
        await busy(sim)
        assert sim.choices.choose("coin", 2) == 0, "unlucky"

    failing = next(r for s in range(50) if not (r := simulate(main, seed=s)).ok)
    path = failing.to_artifact("tests/test_sim.py::main").save(tmp_path / "f.json")
    replayed = replay(ReplayArtifact.load(path), main)
    assert replayed.trace_hash == failing.trace_hash
    assert failing.failure is not None
    assert failing.failure.same_as(replayed.failure)


def test_replay_detects_a_changed_program() -> None:
    original = simulate(busy, seed=2)
    artifact = original.to_artifact("x")

    async def changed(sim: Sim) -> None:
        await busy(sim)
        await asyncio.sleep(1)

    with pytest.raises(ReplayMismatch, match="trace hash"):
        replay(artifact, changed)

    async def diverges(sim: Sim) -> None:
        sim.choices.choose("something else", 3)

    with pytest.raises(ReplayDivergence):
        Sim(ReplayChoices(original.choices)).run(diverges)


def test_check_determinism_passes_for_deterministic_programs() -> None:
    report = check_determinism(busy, runs=50, seed=4)
    assert report.ok, report
    assert report.distinct_hashes == 1
    assert report.replay_matches


def test_check_determinism_catches_real_nondeterminism() -> None:
    leaked = iter(range(10**6))  # state shared across runs: not reset by the simulation

    async def leaky(sim: Sim) -> None:
        sim.loop.record("leak", v=next(leaked))

    report = check_determinism(leaky, runs=5, seed=0)
    assert not report.ok
    assert report.distinct_hashes == 5


def test_config_is_recorded_in_artifacts() -> None:
    cfg = SimConfig(epoch=0.0)

    async def main(sim: Sim) -> float:
        return time.time()

    result = simulate(main, config=cfg)
    assert result.value == 0.0
    assert result.to_artifact("t").config["epoch"] == 0.0


def test_hypothesis_drives_a_sim_shrinks_it_and_the_shrunk_run_replays() -> None:
    from hypothesis import given, settings
    from hypothesis import strategies as st

    from faultbed import HypothesisChoices

    async def racy(sim: Sim) -> None:
        balance = {"v": 100}

        async def withdraw(amount: int) -> None:
            await asyncio.sleep(sim.choices.latency("req.arrive", LatencyDist.uniform(0, 1, 11)))
            current = balance["v"]
            await asyncio.sleep(sim.choices.latency("db.read", LatencyDist.uniform(0, 1, 11)))
            balance["v"] = current - amount

        await asyncio.gather(withdraw(30), withdraw(50))
        assert balance["v"] == 20, f"lost update: {balance['v']}"

    failures: list[SimResult] = []

    @settings(max_examples=300, database=None, derandomize=True, deadline=None)
    @given(st.data())
    def prop(data: st.DataObject) -> None:
        result = Sim(HypothesisChoices(data)).run(racy)
        if not result.ok:
            failures.append(result)
        assert result.ok

    with pytest.raises(AssertionError):
        prop()
    first, shrunk = failures[0], failures[-1]
    assert len([c for c in shrunk.choices if c.value]) <= len([c for c in first.choices if c.value])
    # The shrunk run: the seed shrinks to 0, and only the decisive latency stays non-zero.
    assert shrunk.choices[0].value == 0
    again = Sim.replay_choices(shrunk.choices, racy)
    assert again.trace_hash == shrunk.trace_hash
    assert shrunk.failure is not None
    assert shrunk.failure.same_as(again.failure)


def test_unsupported_api_inside_main_is_a_clear_failure() -> None:
    async def main(sim: Sim) -> None:
        time.sleep(1)

    result = simulate(main)
    assert result.failure is not None
    assert result.failure.exception_type == "UnsupportedInSimulation"
    assert "asyncio.sleep" in result.failure.message
