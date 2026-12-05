"""SimEventLoop: an asyncio event loop that runs entirely in virtual time.

Design (ADR-0001):

* The ready queue is strict FIFO. Each iteration runs exactly the callbacks that were ready
  when it started, like ``asyncio.BaseEventLoop._run_once``.
* Timers live in a heap keyed by ``(when, sequence)``, so equal deadlines fire in insertion
  order.
* When nothing is ready, the virtual clock jumps to the earliest live timer. Nothing ever
  sleeps in real time. If nothing is ready and no timer is pending, the program could never
  make progress on a real loop either, and :class:`SimulationDeadlock` is raised.
* Every network, socket, subprocess, signal and file-descriptor method raises
  :class:`UnsupportedInSimulation`.
"""

from __future__ import annotations

import asyncio
import heapq
import itertools
import logging
import sys
import threading
import weakref
from collections import deque
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine
from typing import TYPE_CHECKING, Any, NoReturn, TypeVar, TypeVarTuple, Unpack, cast

from faultbed.core.errors import SimulationDeadlock, UnsupportedInSimulation
from faultbed.core.trace import Trace
from faultbed.runtime import _compat

if TYPE_CHECKING:
    import concurrent.futures
    import contextvars
    from asyncio.events import _TaskFactory

_T = TypeVar("_T")
_Ts = TypeVarTuple("_Ts")
_ExceptionHandler = Callable[[asyncio.AbstractEventLoop, dict[str, Any]], object]

logger = logging.getLogger(__name__)


def _stop_when_done(fut: asyncio.Future[Any]) -> None:
    fut.get_loop().stop()


class SimEventLoop(asyncio.AbstractEventLoop):
    """A deterministic, virtual-time event loop for pure-async code."""

    def __init__(self, *, trace: Trace | None = None) -> None:
        self.trace: Trace = trace if trace is not None else Trace()
        self._time = 0.0
        self._ready: deque[asyncio.Handle] = deque()
        self._timers: list[tuple[float, int, asyncio.TimerHandle]] = []
        self._timer_seq = itertools.count()
        self._task_seq = itertools.count(1)
        self._live_tasks: dict[asyncio.Task[Any], str] = {}
        self._iterations = 0
        self._stopping = False
        self._closed = False
        self._thread_id: int | None = None
        self._debug = False
        self._exception_handler: _ExceptionHandler | None = None
        self._task_factory: _TaskFactory | None = None
        # Insertion-ordered (unlike WeakSet), so shutdown order is deterministic.
        self._asyncgens: weakref.WeakKeyDictionary[AsyncGenerator[Any, Any], None] = (
            weakref.WeakKeyDictionary()
        )
        self._asyncgens_shutdown_called = False

    # -- clock ---------------------------------------------------------------------------

    def time(self) -> float:
        return self._time

    def record(self, kind: str, **fields: Any) -> None:
        """Append an event to this run's trace, stamped with the current virtual time."""
        self.trace.record(kind, t=self._time, **fields)

    # -- scheduling ------------------------------------------------------------------------

    def call_soon(
        self,
        callback: Callable[[Unpack[_Ts]], object],
        *args: *_Ts,
        context: contextvars.Context | None = None,
    ) -> asyncio.Handle:
        self._check_closed()
        handle = asyncio.Handle(callback, args, self, context)
        self._ready.append(handle)
        return handle

    def call_soon_threadsafe(
        self,
        callback: Callable[[Unpack[_Ts]], object],
        *args: *_Ts,
        context: contextvars.Context | None = None,
    ) -> asyncio.Handle:
        if self._thread_id is not None and threading.get_ident() != self._thread_id:
            raise UnsupportedInSimulation(
                "call_soon_threadsafe was called from another OS thread. Threads cannot be "
                "simulated deterministically; run the work as a coroutine instead."
            )
        return self.call_soon(callback, *args, context=context)

    def call_later(
        self,
        delay: float,
        callback: Callable[[Unpack[_Ts]], object],
        *args: *_Ts,
        context: contextvars.Context | None = None,
    ) -> asyncio.TimerHandle:
        return self.call_at(self._time + delay, callback, *args, context=context)

    def call_at(
        self,
        when: float,
        callback: Callable[[Unpack[_Ts]], object],
        *args: *_Ts,
        context: contextvars.Context | None = None,
    ) -> asyncio.TimerHandle:
        self._check_closed()
        handle = asyncio.TimerHandle(when, callback, args, self, context)
        heapq.heappush(self._timers, (when, next(self._timer_seq), handle))
        return handle

    def _timer_handle_cancelled(self, handle: asyncio.TimerHandle) -> None:
        """Called by ``TimerHandle.cancel()``. Cancelled timers are dropped lazily."""

    # -- futures and tasks -----------------------------------------------------------------

    def create_future(self) -> asyncio.Future[Any]:
        return asyncio.Future(loop=self)

    def create_task(
        self,
        coro: Coroutine[Any, Any, _T],
        *,
        name: str | None = None,
        context: contextvars.Context | None = None,
    ) -> asyncio.Task[_T]:
        self._check_closed()
        if name is None:
            # asyncio's default "Task-N" uses a process-wide counter; ours is per loop.
            name = f"task-{next(self._task_seq)}"
        if self._task_factory is None:
            task: asyncio.Task[_T] = asyncio.Task(coro, loop=self, name=name, context=context)
        else:
            # typeshed's _TaskFactory omits `context`, but asyncio itself passes it.
            factory = cast("Callable[..., asyncio.Task[_T]]", self._task_factory)
            task = factory(self, coro, context=context)
            task.set_name(name)
        parent = asyncio.current_task(self) if self.is_running() else None
        self._live_tasks[task] = name
        self.trace.record(
            "task.create",
            t=self._time,
            task=name,
            parent=parent.get_name() if parent is not None else None,
        )
        return task

    def set_task_factory(self, factory: _TaskFactory | None) -> None:
        if factory is not None and not callable(factory):
            raise TypeError("task factory must be a callable or None")
        self._task_factory = factory

    def get_task_factory(self) -> _TaskFactory | None:
        return self._task_factory

    # -- running ---------------------------------------------------------------------------

    def run_forever(self) -> None:
        self._check_closed()
        self._check_not_running()
        old_hooks = sys.get_asyncgen_hooks()
        self._thread_id = threading.get_ident()
        sys.set_asyncgen_hooks(
            firstiter=self._asyncgen_firstiter_hook, finalizer=self._asyncgen_finalizer_hook
        )
        _compat.set_running_loop(self)
        try:
            while True:
                self._run_once()
                if self._stopping:
                    break
        finally:
            self._stopping = False
            self._thread_id = None
            _compat.set_running_loop(None)
            sys.set_asyncgen_hooks(*old_hooks)

    def run_until_complete(self, future: Awaitable[_T]) -> _T:
        self._check_closed()
        self._check_not_running()
        new_task = not asyncio.isfuture(future)
        fut: asyncio.Future[_T] = asyncio.ensure_future(future, loop=self)
        fut.add_done_callback(_stop_when_done)
        try:
            self.run_forever()
        except BaseException:
            if new_task and fut.done() and not fut.cancelled():
                fut.exception()  # mark retrieved: the caller sees the error we are raising
            raise
        finally:
            fut.remove_done_callback(_stop_when_done)
        if not fut.done():
            raise RuntimeError("Event loop stopped before Future completed.")
        return fut.result()

    def stop(self) -> None:
        self._stopping = True

    def is_running(self) -> bool:
        return self._thread_id is not None

    def is_closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        if self.is_running():
            raise RuntimeError("Cannot close a running event loop")
        if self._closed:
            return
        self._closed = True
        self._ready.clear()
        self._timers.clear()
        self._live_tasks.clear()

    def _check_closed(self) -> None:
        if self._closed:
            raise RuntimeError("Event loop is closed")

    def _check_not_running(self) -> None:
        if self.is_running():
            raise RuntimeError("This event loop is already running")
        if _compat.get_running_loop_or_none() is not None:
            raise RuntimeError("Cannot run the event loop while another loop is running")

    def _run_once(self) -> None:
        timers = self._timers
        while timers and timers[0][2].cancelled():
            heapq.heappop(timers)

        if not self._ready and not self._stopping:
            if not timers:
                self._raise_deadlock()
            when = timers[0][0]
            if when > self._time:
                self._time = when
                self.trace.record("clock.advance", t=when)

        now = self._time
        ready = self._ready
        while timers and timers[0][0] <= now:
            timer = heapq.heappop(timers)[2]
            if not timer.cancelled():
                ready.append(timer)

        for _ in range(len(ready)):
            handle = ready.popleft()
            if not handle.cancelled():
                _compat.run_handle(handle)

        self._iterations += 1
        self._record_finished_tasks()

    def _record_finished_tasks(self) -> None:
        finished = [(task, name) for task, name in self._live_tasks.items() if task.done()]
        for task, name in finished:
            del self._live_tasks[task]
            # Never call task.exception() here: it would silence "exception never retrieved".
            outcome = "cancelled" if task.cancelled() else "done"
            self.trace.record("task.finish", t=self._time, task=name, outcome=outcome)

    def _raise_deadlock(self) -> NoReturn:
        pending = [name for task, name in self._live_tasks.items() if not task.done()]
        raise SimulationDeadlock(
            f"deadlock at virtual t={self._time:.6f}s: no callbacks are ready and no timers "
            f"are pending, but these tasks are still waiting: {', '.join(pending) or '(none)'}"
        )

    # -- async generators ------------------------------------------------------------------

    def _asyncgen_firstiter_hook(self, agen: AsyncGenerator[Any, Any]) -> None:
        self._asyncgens[agen] = None

    def _asyncgen_finalizer_hook(self, agen: AsyncGenerator[Any, Any]) -> None:
        self._asyncgens.pop(agen, None)
        if not self.is_closed():
            self.call_soon_threadsafe(self.create_task, agen.aclose())

    async def shutdown_asyncgens(self) -> None:
        self._asyncgens_shutdown_called = True
        closing = list(self._asyncgens)
        self._asyncgens.clear()
        if not closing:
            return
        results = await asyncio.gather(*(ag.aclose() for ag in closing), return_exceptions=True)
        for result, agen in zip(results, closing, strict=True):
            if isinstance(result, Exception):
                self.call_exception_handler(
                    {
                        "message": f"an error occurred during closing of asynchronous "
                        f"generator {agen!r}",
                        "exception": result,
                        "asyncgen": agen,
                    }
                )

    async def shutdown_default_executor(self, timeout: float | None = None) -> None:  # noqa: ASYNC109
        """There is no real default executor: ``run_in_executor(None, ...)`` runs inline."""

    # -- executors -------------------------------------------------------------------------

    def run_in_executor(
        self,
        executor: concurrent.futures.Executor | None,
        func: Callable[[Unpack[_Ts]], _T],
        *args: *_Ts,
    ) -> asyncio.Future[_T]:
        self._check_closed()
        if executor is not None:
            raise UnsupportedInSimulation(
                "run_in_executor with a real executor would run code on OS threads, which "
                "cannot be simulated deterministically. Pass executor=None to run the "
                "function inline (this under-approximates thread-pool concurrency)."
            )
        fut: asyncio.Future[_T] = self.create_future()
        self.trace.record(
            "executor.inline",
            t=self._time,
            func=getattr(func, "__qualname__", type(func).__qualname__),
        )
        try:
            fut.set_result(func(*args))
        except BaseException as exc:
            if isinstance(exc, KeyboardInterrupt | SystemExit):
                raise
            fut.set_exception(exc)
        return fut

    def set_default_executor(self, executor: Any) -> NoReturn:
        raise UnsupportedInSimulation(
            "set_default_executor: real executors cannot be simulated; "
            "run_in_executor(None, ...) runs functions inline."
        )

    # -- errors and debug ------------------------------------------------------------------

    def get_exception_handler(self) -> _ExceptionHandler | None:
        return self._exception_handler

    def set_exception_handler(self, handler: _ExceptionHandler | None) -> None:
        if handler is not None and not callable(handler):
            raise TypeError(f"A callable object or None is expected, got {handler!r}")
        self._exception_handler = handler

    def default_exception_handler(self, context: dict[str, Any]) -> None:
        message = context.get("message") or "Unhandled exception in event loop"
        exception = context.get("exception")
        exc_info = (type(exception), exception, exception.__traceback__) if exception else None
        logger.error("%s", message, exc_info=exc_info)

    def call_exception_handler(self, context: dict[str, Any]) -> None:
        exception = context.get("exception")
        self.trace.record(
            "loop.exception",
            t=self._time,
            message=str(context.get("message", "")),
            exception=type(exception).__name__ if exception is not None else None,
        )
        if self._exception_handler is None:
            self.default_exception_handler(context)
            return
        try:
            self._exception_handler(self, context)
        except (SystemExit, KeyboardInterrupt):
            raise
        except BaseException as exc:
            self.default_exception_handler(
                {
                    "message": "Unhandled error in exception handler",
                    "exception": exc,
                    "context": context,
                }
            )

    def get_debug(self) -> bool:
        return self._debug

    def set_debug(self, enabled: bool) -> None:
        self._debug = enabled


# -- methods that cannot be simulated ---------------------------------------------------------

_UNSUPPORTED: dict[str, str] = {
    **dict.fromkeys(
        (
            "create_connection",
            "create_server",
            "create_unix_connection",
            "create_unix_server",
            "create_datagram_endpoint",
            "connect_accepted_socket",
            "start_tls",
            "sendfile",
            "sock_recv",
            "sock_recv_into",
            "sock_recvfrom",
            "sock_recvfrom_into",
            "sock_sendall",
            "sock_sendto",
            "sock_connect",
            "sock_accept",
            "sock_sendfile",
            "getaddrinfo",
            "getnameinfo",
        ),
        "real network I/O is not available inside a simulation; route HTTP through the "
        "simulated ASGI app or the outbound HTTP router instead",
    ),
    **dict.fromkeys(
        ("subprocess_exec", "subprocess_shell", "connect_read_pipe", "connect_write_pipe"),
        "subprocesses and pipes cannot be simulated deterministically",
    ),
    **dict.fromkeys(
        ("add_reader", "remove_reader", "add_writer", "remove_writer"),
        "file-descriptor watching needs real I/O, which a simulation does not have",
    ),
    **dict.fromkeys(
        ("add_signal_handler", "remove_signal_handler"),
        "OS signals are not delivered inside a simulation",
    ),
}


def _make_unsupported(name: str, reason: str) -> Callable[..., NoReturn]:
    def unsupported(self: SimEventLoop, *args: Any, **kwargs: Any) -> NoReturn:
        raise UnsupportedInSimulation(f"loop.{name}() is not supported: {reason}.")

    unsupported.__name__ = unsupported.__qualname__ = name
    return unsupported


for _name, _reason in _UNSUPPORTED.items():
    setattr(SimEventLoop, _name, _make_unsupported(_name, _reason))
