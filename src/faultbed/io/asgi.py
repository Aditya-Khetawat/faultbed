"""In-process ASGI service with N simulated worker processes (brief §5.6, ADR-0005).

``sim.asgi(app, workers=N)`` registers host ``<name>.sim`` with the HTTP router and starts N
processes ``<name>-0 .. <name>-N-1``. Each request goes to a worker chosen by
``choose("asgi.<name>.worker", N)`` and runs as a task in that worker's context, through
``httpx.ASGITransport``. A worker crash fails its in-flight requests on the client side
("server disconnected"); a request to a dead worker is refused.

Pass an ASGI app instance (shared Python memory across workers: in-memory state survives
crashes, unlike a real deployment) or a zero-argument factory (fresh app per incarnation).
"""

from __future__ import annotations

import asyncio
import inspect
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from collections.abc import Callable

    from faultbed.runtime.context import Incarnation
    from faultbed.runtime.process import Process
    from faultbed.sim import Sim


def _is_factory(app: Any) -> bool:
    if not callable(app):
        return False
    try:
        params = inspect.signature(app).parameters
    except (TypeError, ValueError):
        return False
    return len(params) == 0


class AsgiService:
    def __init__(self, sim: Sim, app: Any, *, workers: int, name: str) -> None:
        if workers < 1:
            raise ValueError("workers must be >= 1")
        self._sim = sim
        self.name = name
        self.host = f"{name}.sim"
        self._factory: Callable[[], Any] = app if _is_factory(app) else (lambda: app)
        self._apps: dict[int, Any] = {}  # id(incarnation) -> app instance
        self._inflight: dict[int, list[asyncio.Future[httpx.Response]]] = {}
        self.workers: list[Process] = [
            sim.process(f"{name}-{i}", self._worker_main(i)) for i in range(workers)
        ]
        sim.http.route(self.host, self)

    def url(self, path: str = "/") -> str:
        return f"http://{self.host}{path}"

    def client(self, **kwargs: Any) -> httpx.AsyncClient:
        """An AsyncClient whose base URL is this service."""
        return httpx.AsyncClient(base_url=f"http://{self.host}", **kwargs)

    def _worker_main(self, index: int) -> Callable[[], Any]:
        async def run() -> None:
            # The worker idles; requests run as tasks in its context (see start()).
            await asyncio.get_running_loop().create_future()

        run.__name__ = f"{self.name}_worker_{index}"
        return run

    def _app_for(self, inc: Incarnation) -> Any:
        key = id(inc)
        if key not in self._apps:
            self._apps[key] = self._factory()
            self._inflight[key] = []

            def on_crash() -> None:
                self._apps.pop(key, None)
                for fut in self._inflight.pop(key, []):
                    if not fut.done():
                        fut.set_exception(
                            httpx.RemoteProtocolError(
                                f"{self.host}: server disconnected without sending a response "
                                f"(worker {inc.name} crashed)"
                            )
                        )

            inc.on_crash.append(on_crash)
        return self._apps[key]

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
        app = self._app_for(inc)
        inflight = self._inflight[id(inc)]
        inflight.append(fut)

        label = f"serve:{self.host}"

        async def serve() -> None:
            # Runs in the worker's context: if the worker is killed, the count is drained.
            owner = self._sim.io_begin(label)
            try:
                transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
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
