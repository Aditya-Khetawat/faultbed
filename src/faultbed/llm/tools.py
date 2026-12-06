"""``@faultbed.tool``: record agent tool calls and their side effects (brief §5.7).

    @faultbed.tool(effect="refund:{order_id}")
    async def send_refund(order_id: str, amount: int) -> str: ...

Inside a simulation every call is recorded (name, arguments, result or error, the virtual
time it started and took effect, the calling process) in ``sim.tool_calls`` and the trace.
With ``effect``, a *successful* call records the side effect ``effect.format(**arguments)``,
so invariants can say ``at_most_once("refund:o-1")`` directly. Outside a simulation the
decorator does nothing extra.
"""

from __future__ import annotations

import functools
import inspect
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar

F = TypeVar("F", bound=Callable[..., Any])


@dataclass
class ToolCallRecord:
    name: str
    arguments: dict[str, Any]
    started: float
    finished: float | None = None
    result: Any = None
    error: str | None = None
    process: str | None = None
    effect: str | None = None


def _jsonable(value: Any) -> Any:
    try:
        json.dumps(value)
    except TypeError:
        return repr(value)
    return value


def tool[F: Callable[..., Any]](
    fn: F | None = None, *, name: str | None = None, effect: str | Callable[..., str] | None = None
) -> Any:
    def decorate(fn: F) -> F:
        tool_name = name or fn.__name__
        signature = inspect.signature(fn)

        def bind(args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any]:
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()
            return dict(bound.arguments)

        def begin(arguments: dict[str, Any]) -> tuple[Any, ToolCallRecord] | None:
            from faultbed import sim as sim_module
            from faultbed.runtime.context import CURRENT_PROCESS

            sim = sim_module._current
            if sim is None:
                return None
            inc = CURRENT_PROCESS.get()
            record = ToolCallRecord(
                tool_name,
                {k: _jsonable(v) for k, v in arguments.items()},
                started=sim.now,
                process=inc.name if inc is not None else None,
            )
            sim.tool_calls.append(record)
            sim.loop.record(
                "tool.call", tool=tool_name, arguments=record.arguments, process=record.process
            )
            return sim, record

        def finish(
            state: tuple[Any, ToolCallRecord] | None,
            arguments: dict[str, Any],
            result: Any = None,
            error: BaseException | None = None,
        ) -> None:
            if state is None:
                return
            sim, record = state
            record.finished = sim.now
            if error is not None:
                record.error = type(error).__name__
                sim.loop.record("tool.error", tool=tool_name, error=record.error)
                return
            record.result = _jsonable(result)
            if effect is not None:
                key = effect(**arguments) if callable(effect) else effect.format(**arguments)
                record.effect = key
                sim.effect(key, tool=tool_name)
            sim.loop.record("tool.result", tool=tool_name, effect=record.effect)

        if inspect.iscoroutinefunction(fn):

            @functools.wraps(fn)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                arguments = bind(args, kwargs)
                state = begin(arguments)
                try:
                    result = await fn(*args, **kwargs)
                except Exception as exc:
                    finish(state, arguments, error=exc)
                    raise
                finish(state, arguments, result)
                return result

            return async_wrapper  # type: ignore[return-value]

        @functools.wraps(fn)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            arguments = bind(args, kwargs)
            state = begin(arguments)
            try:
                result = fn(*args, **kwargs)
            except Exception as exc:
                finish(state, arguments, error=exc)
                raise
            finish(state, arguments, result)
            return result

        return sync_wrapper  # type: ignore[return-value]

    return decorate(fn) if fn is not None else decorate
