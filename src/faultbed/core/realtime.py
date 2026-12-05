"""A switch that temporarily gives real (not virtual) monotonic clocks back to the process.

The virtual ``time.monotonic``/``time.perf_counter`` installed by
:mod:`faultbed.runtime.patches` consult :func:`is_suspended`. Code that belongs to the test
harness rather than to the simulated program (for example Hypothesis drawing a choice)
wraps itself in :func:`suspended`. See ADR-0002.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

_depth = 0


def is_suspended() -> bool:
    return _depth > 0


@contextmanager
def suspended() -> Iterator[None]:
    global _depth
    _depth += 1
    try:
        yield
    finally:
        _depth -= 1
