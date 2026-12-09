"""In-process ASGI service with N simulated worker processes (ADR-0005).

``sim.asgi(app, workers=N)`` registers host ``<name>.sim`` with the HTTP router and starts N
processes ``<name>-0 .. <name>-N-1``. Each request goes to a worker chosen by
``choose("asgi.<name>.worker", N)`` and runs as a task in that worker's context, through
``httpx.ASGITransport``. A worker crash fails its in-flight requests on the client side
("server disconnected"); a request to a dead worker is refused.

Pass an ASGI app instance (shared Python memory across workers: in-memory state survives
crashes, unlike a real deployment) or a zero-argument factory (fresh app per incarnation).

Lifespan, as uvicorn runs it (``lifespan="auto"`` by default): each worker incarnation sends
``lifespan.startup`` and serves requests once the app answers ``startup.complete``; requests
that reach it earlier wait. ``startup.failed`` is a process error. An app that does not
support the protocol (it raises or returns on the lifespan scope) is served without it,
unless ``lifespan="on"``. A graceful crash and the end of a run send ``lifespan.shutdown``;
a kill does not, as with ``kill -9``. State the lifespan yields reaches each request's scope.
"""

from __future__ import annotations

import asyncio
import inspect
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

import httpx

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, MutableMapping

    from faultbed.runtime.context import Incarnation
    from faultbed.runtime.loop import SimEventLoop
    from faultbed.runtime.process import Process
    from faultbed.sim import Sim

    Message = MutableMapping[str, Any]

LifespanMode = Literal["auto", "on", "off"]


def _is_factory(app: Any) -> bool:
    if not callable(app):
        return False
    try:
        params = inspect.signature(app).parameters
    except (TypeError, ValueError):
        return False
    return len(params) == 0


def _with_state(app: Any, state: dict[str, Any]) -> Any:
    """Give every request a shallow copy of the lifespan state, as uvicorn does."""

    async def app_with_state(scope: Message, receive: Any, send: Any) -> None:
        if scope["type"] in ("http", "websocket"):
            scope = {**scope, "state": dict(state)}
        await app(scope, receive, send)

    return app_with_state


class _Lifespan:
    """The server side of one incarnation's lifespan protocol."""

    def __init__(self, loop: SimEventLoop, service: str, worker: int, inc: Incarnation) -> None:
        self._loop = loop
        self._inc = inc
        self._service = service
        self._worker = worker
        self._startup_sent = False
        self.state: dict[str, Any] = {}
        #: The app's answer to lifespan.startup.
        self.outcome: asyncio.Future[Message] = loop.create_future()

    async def receive(self) -> Message:
        if not self._startup_sent:
            self._startup_sent = True
            return {"type": "lifespan.startup"}
        try:
            # Nothing more until the server stops: a graceful crash or the end of the run
            # cancels this task. A kill never resumes it, so no shutdown runs.
            await self._loop.create_future()
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if task is not None:
                task.uncancel()
            self._record("shutdown", "sent")
        return {"type": "lifespan.shutdown"}

    async def send(self, message: Message) -> None:
        kind = message["type"]
        if kind.startswith("lifespan.startup.") and not self.outcome.done():
            self.outcome.set_result(message)
        elif kind.startswith("lifespan.shutdown."):
            self._record("shutdown", kind.rsplit(".", 1)[1])

    def _record(self, phase: str, outcome: str) -> None:
        if self._inc.killed:
            # A killed incarnation's tasks are closed after the run; nothing of it is recorded.
            return
        self._loop.record(
            "asgi.lifespan",
            service=self._service,
            worker=self._worker,
            phase=phase,
            outcome=outcome,
        )


@dataclass
class _Instance:
    """The app as one worker incarnation runs it."""

    app: Any
    ready: asyncio.Future[bool]
    serve_app: Any = None
    inflight: list[asyncio.Future[httpx.Response]] = field(default_factory=list)


class AsgiService:
    def __init__(
        self, sim: Sim, app: Any, *, workers: int, name: str, lifespan: LifespanMode = "auto"
    ) -> None:
        if workers < 1:
            raise ValueError("workers must be >= 1")
        if lifespan not in ("auto", "on", "off"):
            raise ValueError(f"lifespan must be 'auto', 'on' or 'off', not {lifespan!r}")
        self._sim = sim
        self.name = name
        self.host = f"{name}.sim"
        self.lifespan: LifespanMode = lifespan
        self._factory: Callable[[], Any] = app if _is_factory(app) else (lambda: app)
        self._instances: dict[int, _Instance] = {}  # id(incarnation) -> its app
        self.workers: list[Process] = [
            sim.process(f"{name}-{i}", self._worker_main(i)) for i in range(workers)
        ]
        sim.http.route(self.host, self)

    def url(self, path: str = "/") -> str:
        return f"http://{self.host}{path}"

    def client(self, **kwargs: Any) -> httpx.AsyncClient:
        """An AsyncClient whose base URL is this service."""
        return httpx.AsyncClient(base_url=f"http://{self.host}", **kwargs)

    def _worker_main(self, index: int) -> Callable[[], Awaitable[None]]:
        async def run() -> None:
            from faultbed.runtime.context import CURRENT_PROCESS

            inc = CURRENT_PROCESS.get()
            assert inc is not None
            instance = self._instance_for(inc)
            if not instance.ready.done():
                try:
                    state = await self._startup(instance.app, index, inc)
                except BaseException:
                    instance.ready.set_result(False)
                    raise
                if state is not None:
                    instance.serve_app = _with_state(instance.app, state)
                instance.ready.set_result(True)
            # The worker idles; requests run as tasks in its context (see start()).
            await asyncio.get_running_loop().create_future()

        run.__name__ = f"{self.name}_worker_{index}"
        return run

    async def _startup(self, app: Any, index: int, inc: Incarnation) -> dict[str, Any] | None:
        """Run lifespan startup; return the lifespan state, or None if it is not supported."""
        loop = self._sim.loop
        lifespan = _Lifespan(loop, self.name, index, inc)
        scope = {
            "type": "lifespan",
            "asgi": {"version": "3.0", "spec_version": "2.0"},
            "state": lifespan.state,
        }
        task = loop.create_task(
            app(scope, lifespan.receive, lifespan.send), name=f"{self.name}-{index}.lifespan"
        )
        # A failed startup or shutdown is reported through lifespan messages (and recorded);
        # the exception the app re-raises afterwards is retrieved here, as uvicorn logs it.
        task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
        await asyncio.wait([task, lifespan.outcome], return_when=asyncio.FIRST_COMPLETED)
        if not lifespan.outcome.done():
            # The app finished (raised or returned) without answering: no lifespan support.
            error = None if task.cancelled() else task.exception()
            if self.lifespan == "on":
                raise RuntimeError(
                    f"{self.host}: worker {index}: the app does not support the ASGI lifespan "
                    f"protocol (lifespan='on'): {error!r}"
                ) from error
            loop.record(
                "asgi.lifespan", service=self.name, worker=index, phase="startup",
                outcome="unsupported",
            )  # fmt: skip
            return None
        message = lifespan.outcome.result()
        if message["type"] == "lifespan.startup.failed":
            loop.record(
                "asgi.lifespan", service=self.name, worker=index, phase="startup", outcome="failed"
            )
            raise RuntimeError(
                f"{self.host}: worker {index}: lifespan startup failed: "
                f"{message.get('message', '')}"
            )
        loop.record(
            "asgi.lifespan", service=self.name, worker=index, phase="startup", outcome="complete"
        )
        return lifespan.state

    def _instance_for(self, inc: Incarnation) -> _Instance:
        key = id(inc)
        if key not in self._instances:
            app = self._factory()
            instance = _Instance(app=app, ready=self._sim.loop.create_future(), serve_app=app)
            if self.lifespan == "off":
                instance.ready.set_result(True)
            self._instances[key] = instance

            def on_crash() -> None:
                gone = self._instances.pop(key, None)
                for fut in gone.inflight if gone is not None else []:
                    if not fut.done():
                        fut.set_exception(
                            httpx.RemoteProtocolError(
                                f"{self.host}: server disconnected without sending a response "
                                f"(worker {inc.name} crashed)"
                            )
                        )

            inc.on_crash.append(on_crash)
        return self._instances[key]

    def start(self, request: httpx.Request) -> asyncio.Future[httpx.Response]:
        loop = self._sim.loop
        fut: asyncio.Future[httpx.Response] = loop.create_future()
        index = self._sim.choices.choose(f"asgi.{self.name}.worker", len(self.workers))
        worker = self.workers[index]
        inc = worker.incarnation
        loop.record(
            "asgi.request",
            service=self.name,
            worker=index,
            method=request.method,
            path=request.url.path,
        )
        if inc is None or not inc.alive:
            fut.set_exception(
                httpx.ConnectError(f"{self.host}: connection refused (worker {index} is down)")
            )
            return fut
        instance = self._instance_for(inc)
        inflight = instance.inflight
        inflight.append(fut)

        label = f"serve:{self.host}"

        async def serve() -> None:
            # Runs in the worker's context: if the worker is killed, the count is drained.
            owner = self._sim.io_begin(label)
            # A worker serves once its lifespan startup has completed.
            if not instance.ready.done():
                await asyncio.shield(instance.ready)
            if not instance.ready.result():
                self._sim.io_end(label, owner)
                if fut in inflight:
                    inflight.remove(fut)
                if not fut.done():
                    fut.set_exception(
                        httpx.ConnectError(
                            f"{self.host}: connection refused (worker {index} failed to start)"
                        )
                    )
                return
            try:
                transport = httpx.ASGITransport(app=instance.serve_app, raise_app_exceptions=False)
                response = await transport.handle_async_request(request)
                body = await response.aread()
                result = httpx.Response(
                    response.status_code, headers=response.headers, content=body
                )
            except Exception as exc:  # pragma: no cover - ASGITransport reports app errors as 500
                loop.record("asgi.error", service=self.name, exception=type(exc).__name__)
                result = httpx.Response(500, text="internal server error")
            if result.status_code >= 500:
                loop.record("asgi.server_error", service=self.name, status=result.status_code)
            self._sim.io_end(label, owner)
            if fut in inflight:
                inflight.remove(fut)
            if not fut.done():
                fut.set_result(result)

        loop.create_task(serve(), context=inc.context.copy())
        return fut
