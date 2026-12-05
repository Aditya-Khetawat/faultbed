from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from faultbed.core.choices import (
    Choice,
    HypothesisChoices,
    LatencyDist,
    ReplayChoices,
    SeededChoices,
)
from faultbed.core.errors import ReplayDivergence


def drive(source: SeededChoices | ReplayChoices | HypothesisChoices) -> list[object]:
    """A fixed sequence of calls, used to compare sources."""
    out: list[object] = []
    out.append(source.choose("worker", 3))
    out.append(source.latency("db.latency", LatencyDist.uniform(0.001, 0.050, steps=50)))
    out.append(source.chance("webhook.duplicate", 0.3))
    out.append(source.choose("single", 1))
    out.append(source.latency("fixed", LatencyDist.fixed(0.5)))
    return out


# --- LatencyDist --------------------------------------------------------------------------


def test_uniform_latency_is_discrete_and_starts_at_low() -> None:
    d = LatencyDist.uniform(0.0, 0.010, steps=11)
    assert d.n == 11
    assert d.value(0) == 0.0
    assert d.value(10) == pytest.approx(0.010)
    assert d.value(5) == pytest.approx(0.005)


def test_explicit_latency_values_must_be_sorted_and_non_negative() -> None:
    assert LatencyDist.of(0.1, 0.2, 0.2).values == (0.1, 0.2, 0.2)
    with pytest.raises(ValueError, match="ascending"):
        LatencyDist.of(0.2, 0.1)
    with pytest.raises(ValueError, match="non-negative"):
        LatencyDist.of(-1.0)
    with pytest.raises(ValueError, match="at least one"):
        LatencyDist.of()


# --- SeededChoices ------------------------------------------------------------------------


def test_seeded_choices_are_reproducible_and_seed_dependent() -> None:
    assert drive(SeededChoices(7)) == drive(SeededChoices(7))
    assert any(drive(SeededChoices(s)) != drive(SeededChoices(7)) for s in range(20))


def test_choose_is_in_range_and_recorded() -> None:
    src = SeededChoices(1)
    values = [src.choose("k", 5) for _ in range(200)]
    assert set(values) == set(range(5))
    assert src.recorded[:3] == [Choice("k", 5, v) for v in values[:3]]
    assert len(src.recorded) == 200


def test_choose_rejects_empty_range() -> None:
    with pytest.raises(ValueError, match="n >= 1"):
        SeededChoices(0).choose("k", 0)


def test_chance_extremes_do_not_consume_choices() -> None:
    src = SeededChoices(3)
    assert src.chance("never", 0.0) is False
    assert src.chance("always", 1.0) is True
    assert src.recorded == []


def test_chance_frequency_is_close_to_p() -> None:
    src = SeededChoices(11)
    hits = sum(src.chance("dup", 0.2) for _ in range(5000))
    assert 900 < hits < 1100


def test_zero_is_the_benign_choice() -> None:
    replay = ReplayChoices([Choice("dup", 1000, 0), Choice("lat", 50, 0)])
    assert replay.chance("dup", 0.5) is False
    assert replay.latency("lat", LatencyDist.uniform(0.001, 0.05, steps=50)) == 0.001


def test_on_choice_hook_sees_every_choice() -> None:
    seen: list[Choice] = []
    src = SeededChoices(5)
    src.on_choice = seen.append
    drive(src)
    assert seen == src.recorded


# --- ReplayChoices ------------------------------------------------------------------------


def test_replay_reproduces_a_recorded_run() -> None:
    original = SeededChoices(42)
    first = drive(original)
    replay = ReplayChoices(original.recorded)
    assert drive(replay) == first
    assert replay.recorded == original.recorded
    assert replay.remaining == 0


def test_replay_detects_kind_or_range_divergence() -> None:
    replay = ReplayChoices([Choice("a", 3, 1)])
    with pytest.raises(ReplayDivergence, match=r"choice #0.*'a'.*'b'"):
        replay.choose("b", 3)
    replay = ReplayChoices([Choice("a", 3, 1)])
    with pytest.raises(ReplayDivergence, match="n=4"):
        replay.choose("a", 4)


def test_replay_exhaustion_is_an_error_by_default_or_zero_if_asked() -> None:
    with pytest.raises(ReplayDivergence, match="exhausted"):
        ReplayChoices([]).choose("a", 3)
    assert ReplayChoices([], on_exhausted="zero").choose("a", 3) == 0


def test_replay_from_plain_integers_skips_kind_checks() -> None:
    replay = ReplayChoices([2, 0])
    assert replay.choose("anything", 3) == 2
    assert replay.choose("else", 9) == 0
    with pytest.raises(ReplayDivergence, match="out of range"):
        ReplayChoices([5]).choose("k", 3)


# --- HypothesisChoices --------------------------------------------------------------------


@settings(max_examples=30, database=None)
@given(st.data())
def test_hypothesis_choices_are_in_range(data: st.DataObject) -> None:
    src = HypothesisChoices(data)
    out = drive(src)
    assert 0 <= out[0] < 3  # type: ignore[operator]
    assert len(src.recorded) == 5  # chance(0.3) draws; fixed latency and n=1 record too


def test_hypothesis_shrinks_choices_towards_zero() -> None:
    found: list[list[Choice]] = []

    @settings(max_examples=500, database=None, derandomize=True)
    @given(st.data())
    def prop(data: st.DataObject) -> None:
        src = HypothesisChoices(data)
        values = [src.choose(f"k{i}", 100) for i in range(5)]
        found.append(list(src.recorded))
        assert sum(values) < 150

    with pytest.raises(AssertionError):
        prop()
    smallest = found[-1]  # Hypothesis replays the shrunk example last
    assert sum(c.value for c in smallest) == 150
