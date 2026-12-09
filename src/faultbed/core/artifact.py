"""Replay artifacts: everything needed to re-run one simulation exactly.

The artifact stores the **recorded choice sequence**, not just a seed, so replay stays exact
even if random-number details change. It also stores the faultbed and Python versions, the
test id, the configuration and the expected trace hash.
"""

from __future__ import annotations

import json
import platform
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from faultbed.core.choices import Choice

FORMAT_VERSION = 1


def _faultbed_version() -> str:
    from faultbed import __version__

    return __version__


@dataclass
class Failure:
    """Why a run failed, in deterministic terms."""

    kind: str  # "exception", "invariant", "deadlock", "liveness", ...
    message: str
    exception_type: str | None = None
    virtual_time: float = 0.0
    trace_position: int = 0
    invariant: str | None = None

    def same_as(self, other: Failure | None) -> bool:
        """Same failure, ignoring the message (which may contain object addresses)."""
        return other is not None and (
            self.kind,
            self.exception_type,
            self.invariant,
            self.virtual_time,
            self.trace_position,
        ) == (
            other.kind,
            other.exception_type,
            other.invariant,
            other.virtual_time,
            other.trace_position,
        )


@dataclass
class ReplayArtifact:
    """Everything needed to re-run one simulation exactly: the test, its choices and config,
    and the trace hash the replay must match. Saved as JSON by ``save``/``load``."""

    test_id: str
    choices: list[Choice]
    trace_hash: str
    config: dict[str, Any] = field(default_factory=dict)
    failure: Failure | None = None
    faultbed_version: str = field(default_factory=_faultbed_version)
    python_version: str = field(default_factory=platform.python_version)
    format_version: int = FORMAT_VERSION

    def to_dict(self) -> dict[str, Any]:
        kinds: list[str] = []
        index: dict[str, int] = {}
        seq: list[list[int]] = []
        for c in self.choices:
            if c.kind not in index:
                index[c.kind] = len(kinds)
                kinds.append(c.kind)
            seq.append([index[c.kind], c.n, c.value])
        return {
            "format_version": self.format_version,
            "faultbed_version": self.faultbed_version,
            "python_version": self.python_version,
            "test_id": self.test_id,
            "config": self.config,
            "trace_hash": self.trace_hash,
            "failure": asdict(self.failure) if self.failure is not None else None,
            "choices": {"kinds": kinds, "seq": seq},
        }

    @classmethod
    def from_dict(cls, doc: dict[str, Any]) -> ReplayArtifact:
        version = doc.get("format_version")
        if version != FORMAT_VERSION:
            raise ValueError(
                f"unsupported replay artifact format_version {version!r} "
                f"(this faultbed reads version {FORMAT_VERSION})"
            )
        kinds: list[str] = doc["choices"]["kinds"]
        choices = [Choice(kinds[k], n, v) for k, n, v in doc["choices"]["seq"]]
        failure = Failure(**doc["failure"]) if doc.get("failure") is not None else None
        return cls(
            test_id=doc["test_id"],
            choices=choices,
            trace_hash=doc["trace_hash"],
            config=doc.get("config", {}),
            failure=failure,
            faultbed_version=doc["faultbed_version"],
            python_version=doc["python_version"],
            format_version=version,
        )

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=1, sort_keys=False)

    @classmethod
    def from_json(cls, text: str) -> ReplayArtifact:
        return cls.from_dict(json.loads(text))

    def save(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.to_json(), encoding="utf-8")
        return path

    @classmethod
    def load(cls, path: str | Path) -> ReplayArtifact:
        return cls.from_json(Path(path).read_text(encoding="utf-8"))
