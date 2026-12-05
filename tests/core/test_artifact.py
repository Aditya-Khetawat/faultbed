from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from faultbed.core.artifact import FORMAT_VERSION, Failure, ReplayArtifact
from faultbed.core.choices import Choice

if TYPE_CHECKING:
    from pathlib import Path


def make() -> ReplayArtifact:
    return ReplayArtifact(
        test_id="tests/test_x.py::test_y",
        choices=[Choice("sim.seed", 2**32, 99), Choice("worker", 2, 1), Choice("worker", 2, 0)],
        trace_hash="ab" * 32,
        config={"epoch": 1735689600.0, "seed": 4127},
        failure=Failure(
            kind="exception",
            message="assert 2 <= 1",
            exception_type="AssertionError",
            virtual_time=12.4,
            trace_position=57,
        ),
    )


def test_round_trip_through_json(tmp_path: Path) -> None:
    art = make()
    path = tmp_path / "a.json"
    art.save(path)
    loaded = ReplayArtifact.load(path)
    assert loaded == art


def test_json_stores_versions_and_a_compact_choice_table() -> None:
    doc = json.loads(make().to_json())
    assert doc["format_version"] == FORMAT_VERSION
    assert doc["faultbed_version"]
    assert doc["python_version"].count(".") == 2
    assert doc["choices"]["kinds"] == ["sim.seed", "worker"]
    assert doc["choices"]["seq"] == [[0, 2**32, 99], [1, 2, 1], [1, 2, 0]]


def test_unknown_format_version_is_rejected(tmp_path: Path) -> None:
    doc = json.loads(make().to_json())
    doc["format_version"] = FORMAT_VERSION + 1
    path = tmp_path / "future.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(ValueError, match="format_version"):
        ReplayArtifact.load(path)


def test_artifact_without_failure() -> None:
    art = make()
    art.failure = None
    assert ReplayArtifact.from_json(art.to_json()) == art
