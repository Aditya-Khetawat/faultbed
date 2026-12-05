from __future__ import annotations

import hashlib

import pytest

from faultbed.core.trace import Trace


def test_events_are_numbered_and_canonicalised() -> None:
    trace = Trace()
    trace.record("a", t=0.0, z=1, b="x")
    trace.record("b", t=1.5)
    assert [e["seq"] for e in trace.events] == [0, 1]
    assert list(trace.lines()) == [
        '{"b":"x","kind":"a","seq":0,"t":0.0,"z":1}',
        '{"kind":"b","seq":1,"t":1.5}',
    ]


def test_hash_is_blake2b_over_canonical_lines() -> None:
    trace = Trace()
    trace.record("a", t=0.0)
    trace.record("b", t=2.0, n=[1, 2])
    expected = hashlib.blake2b(digest_size=32)
    for line in trace.lines():
        expected.update(line.encode() + b"\n")
    assert trace.hexdigest() == expected.hexdigest()


def test_equal_traces_hash_equal_and_different_traces_differ() -> None:
    a, b, c = Trace(), Trace(), Trace()
    for t in (a, b):
        t.record("x", t=1.0, v=1)
    c.record("x", t=1.0, v=2)
    assert a.hexdigest() == b.hexdigest() != c.hexdigest()


def test_non_json_or_nan_values_are_rejected() -> None:
    trace = Trace()
    with pytest.raises(TypeError):
        trace.record("x", t=0.0, obj=object())
    with pytest.raises(ValueError, match="Out of range float"):
        trace.record("x", t=float("nan"))
