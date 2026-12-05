"""Which simulated process the running code belongs to.

Tasks inherit ``contextvars`` from the code that creates them, so setting
:data:`CURRENT_PROCESS` once in a process's root context makes every task, callback and timer
it spawns carry its :class:`Incarnation`. The loop uses that to drop work belonging to a
killed incarnation.
"""

from __future__ import annotations

import contextvars
import weakref
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import asyncio
    from collections.abc import Callable

    from faultbed.runtime.process import Process


@dataclass(eq=False)
class Incarnation:
    """One run of a process, from start to crash. A restart creates a new incarnation."""

    process: Process
    number: int
    pid: int
    #: False once crashed (either mode).
    alive: bool = True
    #: True if crashed with kill -9 semantics: none of its callbacks may run again.
    killed: bool = False
    tasks: weakref.WeakKeyDictionary[asyncio.Task[Any], None] = field(
        default_factory=weakref.WeakKeyDictionary
    )
    #: The context the incarnation's root task runs in; copy it to run work "inside" it.
    context: contextvars.Context = field(default_factory=contextvars.Context)
    #: Called (in order) when the incarnation crashes, e.g. to fail in-flight requests.
    on_crash: list[Callable[[], None]] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.process.name


CURRENT_PROCESS: contextvars.ContextVar[Incarnation | None] = contextvars.ContextVar(
    "faultbed_current_process", default=None
)
