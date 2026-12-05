"""Structured trace of a simulation run, hashed with BLAKE2b over canonical JSON lines.

Every event is a flat JSON object with at least ``seq`` (position in the trace), ``kind``
and ``t`` (virtual time). Values must be plain JSON: anything that could differ between
runs of the same program (object ids, addresses, wall-clock time) must never be recorded.
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterator

JSONValue = Any  # recursive JSON types are not worth the mypy noise here
DIGEST_SIZE = 32


def canonical_json(obj: JSONValue) -> str:
    """Serialise ``obj`` to the one canonical JSON form used for hashing."""
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


class Trace:
    """An append-only event log with an incrementally maintained hash."""

    __slots__ = ("_events", "_hash", "_lines")

    def __init__(self) -> None:
        self._events: list[dict[str, JSONValue]] = []
        self._lines: list[str] = []
        self._hash = hashlib.blake2b(digest_size=DIGEST_SIZE)

    def record(self, kind: str, *, t: float, **fields: JSONValue) -> None:
        """Append one event. Raises ``TypeError``/``ValueError`` for non-JSON or NaN values."""
        event: dict[str, JSONValue] = {"seq": len(self._events), "kind": kind, "t": t, **fields}
        line = canonical_json(event)  # validates before anything is mutated
        self._events.append(event)
        self._lines.append(line)
        self._hash.update(line.encode("utf-8") + b"\n")

    @property
    def events(self) -> list[dict[str, JSONValue]]:
        return self._events

    def lines(self) -> Iterator[str]:
        return iter(self._lines)

    def hexdigest(self) -> str:
        return self._hash.hexdigest()

    def __len__(self) -> int:
        return len(self._events)
