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
import threading  # faultbed: ignore[FB002] - thread identity checks and guards
import weakref
from collections import deque
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine
from typing import TYPE_CHECKING, Any, NoReturn, TypeVar, TypeVarTuple, Unpack, cast

from faultbed.core.errors import SimulationDeadlock, UnsupportedInSimulation
from faultbed.core.trace import Trace
from faultbed.runtime import _compat
from faultbed.runtime.context import CURRENT_PROCESS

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


class SimFuture(asyncio.Future[Any]):
    """A future that hashes by its creation number on the loop, not by ``id()``: a set of
    futures then iterates in the same order on every run."""

    def __init__(self, *, loop: SimEventLoop) -> None:
        self._faultbed_hash = loop.next_object_hash()
        super().__init__(loop=loop)

    def __hash__(self) -> int:
        return self._faultbed_hash


class SimTask(asyncio.Task[Any]):
    """A task that hashes by its creation number on the loop, not by ``id()``. Programs
    keep background tasks in sets (as the asyncio docs recommend) and iterate them; with
    ``id()`` hashes that order follows memory addresses and differs between runs."""

    def __init__(self, coro: Any, *, loop: SimEventLoop, **kwargs: Any) -> None:
        # Set before Task.__init__: an eager task runs its first step inside it.
        self._faultbed_hash = loop.next_object_hash()
        super().__init__(coro, loop=loop, **kwargs)

    def __hash__(self) -> int:
        return self._faultbed_hash


class SimEventLoop(asyncio.AbstractEventLoop):
    """A deterministic, virtual-time event loop for pure-async code."""

    def __init__(self, *, trace: Trace | None = None) -> None:
        self.trace: Trace = trace if trace is not None else Trace()
        self._time = 0.0
        self._ready: deque[asyncio.Handle] = deque()
        self._timers: list[tuple[float, int, asyncio.TimerHandle]] = []
        self._timer_seq = itertools.count()
        self._task_seq = itertools.count(1)
        self._object_hash_seq = itertools.count(1)
        # Weak, so tracing never extends a task's lifetime (that would change when asyncio
        # reports "exception was never retrieved" or "destroyed but pending").
        self._live_tasks: dict[weakref.ref[asyncio.Task[Any]], str] = {}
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
        #: Called with the new virtual time whenever the clock jumps (determinism patches).
        self.on_clock_advance: Callable[[float], None] | None = None
        #: Called after every loop iteration (invariant checks, quiescence detection).
        self.on_iteration_end: Callable[[], None] | None = None
        # Set once any process incarnation is killed; enables the per-callback check.
        self._killed_any = False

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
        return SimFuture(loop=self)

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
            name = self.next_task_name()
        if self._task_factory is None:
            task: asyncio.Task[_T] = SimTask(coro, loop=self, name=name, context=context)
        else:
            # typeshed's _TaskFactory omits `context`, but asyncio itself passes it.
            factory = cast("Callable[..., asyncio.Task[_T]]", self._task_factory)
            task = factory(self, coro, context=context)
            task.set_name(name)
        self._register_task(task, name, context)
        return task

    def next_object_hash(self) -> int:
        """The hash of the next task or future: its creation number on this loop."""
        return next(self._object_hash_seq)

    def next_task_name(self) -> str:
        """A deterministic name for a task (asyncio's "Task-N" counter is process-wide)."""
        return f"task-{next(self._task_seq)}"

    def adopt_task(self, task: asyncio.Task[Any], context: contextvars.Context | None) -> None:
        """Track a task that was created without ``loop.create_task`` (an eager task made
        by ``asyncio.eager_task_factory``): ownership, tracing and teardown, as for others."""
        self._register_task(task, task.get_name(), context, eager=True)

    def _register_task(
        self,
        task: asyncio.Task[Any],
        name: str,
        context: contextvars.Context | None,
        *,
        eager: bool = False,
    ) -> None:
        parent = asyncio.current_task(self) if self.is_running() else None
        if parent is task:
            parent = None  # an eager task runs its first step inside its own creation
        self._live_tasks[weakref.ref(task)] = name
        owner = CURRENT_PROCESS.get() if context is None else context.get(CURRENT_PROCESS)
        if owner is not None:
            owner.tasks[task] = None
        fields: dict[str, Any] = {
            "task": name,
            "parent": parent.get_name() if parent is not None else None,
            "process": owner.name if owner is not None else None,
        }
        if eager:
            fields["eager"] = True
        self.trace.record("task.create", t=self._time, **fields)

    def tasks_in_creation_order(self) -> list[asyncio.Task[Any]]:
        """Unfinished tasks created on this loop, oldest first (unlike ``all_tasks()``,
        whose set order depends on memory addresses)."""
        return [t for ref in self._live_tasks if (t := ref()) is not None and not t.done()]

    def note_killed_incarnation(self) -> None:
        """A process incarnation was killed: from now on, drop callbacks that belong to it."""
        self._killed_any = True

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
                if self.on_clock_advance is not None:
                    self.on_clock_advance(when)

        now = self._time
        ready = self._ready
        while timers and timers[0][0] <= now:
            timer = heapq.heappop(timers)[2]
            if not timer.cancelled():
                ready.append(timer)

        for _ in range(len(ready)):
            handle = ready.popleft()
            if not handle.cancelled():
                # Checked per handle, not per batch: a kill earlier in this batch must stop
                # the dead process's callbacks that are already queued behind it.
                if self._killed_any:
                    owner = handle.get_context().get(CURRENT_PROCESS)
                    if owner is not None and owner.killed:
                        handle = None  # type: ignore[assignment]
                        continue  # kill -9: work of a dead process never runs again
                _compat.run_handle(handle)
            # Drop the reference now, as BaseEventLoop does: otherwise a finished task
            # outlives its last step and "exception never retrieved" is reported late.
            handle = None  # type: ignore[assignment]

        self._iterations += 1
        self._record_finished_tasks()
        if self.on_iteration_end is not None:
            self.on_iteration_end()

    def has_ready(self) -> bool:
        """True if callbacks are ready to run at the current virtual instant."""
        return bool(self._ready)

    def _record_finished_tasks(self) -> None:
        finished: list[tuple[weakref.ref[asyncio.Task[Any]], str, str]] = []
        for ref, name in self._live_tasks.items():
            task = ref()
            if task is None:
                finished.append((ref, name, "freed"))
            elif task.done():
                # Never call task.exception(): it would silence "exception never retrieved".
                finished.append((ref, name, "cancelled" if task.cancelled() else "done"))
        task = None
        for ref, name, outcome in finished:
            del self._live_tasks[ref]
            self.trace.record("task.finish", t=self._time, task=name, outcome=outcome)

    def _raise_deadlock(self) -> NoReturn:
        pending = [
            name
            for ref, name in self._live_tasks.items()
            if (task := ref()) is not None and not task.done()
        ]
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
        # A generator that is mid-await belongs to a task of a killed process (a zombie that
        # never resumes): aclose() cannot run it. It is closed with its coroutine later.
        closing = [ag for ag in self._asyncgens if not getattr(ag, "ag_running", False)]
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

    # -- methods that cannot be simulated (reasons in _UNSUPPORTED below) ----------------

    def create_connection(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("create_connection")

    def create_server(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("create_server")

    def create_unix_connection(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("create_unix_connection")

    def create_unix_server(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("create_unix_server")

    def create_datagram_endpoint(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("create_datagram_endpoint")

    def connect_accepted_socket(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("connect_accepted_socket")

    def start_tls(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("start_tls")

    def sendfile(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("sendfile")

    def sock_recv(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("sock_recv")

    def sock_recv_into(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("sock_recv_into")

    def sock_recvfrom(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("sock_recvfrom")

    def sock_recvfrom_into(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("sock_recvfrom_into")

    def sock_sendall(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("sock_sendall")

    def sock_sendto(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("sock_sendto")

    def sock_connect(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("sock_connect")

    def sock_accept(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("sock_accept")

    def sock_sendfile(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("sock_sendfile")

    def getaddrinfo(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("getaddrinfo")

    def getnameinfo(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("getnameinfo")

    def subprocess_exec(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("subprocess_exec")

    def subprocess_shell(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("subprocess_shell")

    def connect_read_pipe(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("connect_read_pipe")

    def connect_write_pipe(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("connect_write_pipe")

    def add_reader(self, *args: Any, **kwargs: Any) -> NoReturn:  # type: ignore[override]
        _unsupported("add_reader")

    def remove_reader(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("remove_reader")

    def add_writer(self, *args: Any, **kwargs: Any) -> NoReturn:  # type: ignore[override]
        _unsupported("add_writer")

    def remove_writer(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("remove_writer")

    def add_signal_handler(self, *args: Any, **kwargs: Any) -> NoReturn:  # type: ignore[override]
        _unsupported("add_signal_handler")

    def remove_signal_handler(self, *args: Any, **kwargs: Any) -> NoReturn:
        _unsupported("remove_signal_handler")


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


def _unsupported(name: str) -> NoReturn:
    raise UnsupportedInSimulation(f"loop.{name}() is not supported: {_UNSUPPORTED[name]}.")
