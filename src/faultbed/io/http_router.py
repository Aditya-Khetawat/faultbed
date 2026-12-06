"""Outbound HTTP inside a simulation (ADR-0005).

While a run is active, ``httpx.AsyncHTTPTransport.handle_async_request`` (the transport
behind every ``httpx.AsyncClient``, including clients inside SDKs) is replaced by
:meth:`HttpRouter.handle`. Requests go to the target registered for their host:

* an :class:`~faultbed.io.asgi.AsgiService` (``sim.asgi(app)``), served by a worker process;
* an async handler ``async def handler(request: httpx.Request) -> httpx.Response``, run as
  an independent "external service" (a client crash or timeout does not stop it).

An unrouted request fails the run. Faults: latency, 5xx, response lost, crash points of the
calling process, and client timeouts enforced in virtual time.

Transports created during a run also skip building their real connection pool (and so the
~0.2 s SSL context setup per client): no real connection is ever made inside a simulation.
"""

from __future__ import annotations

import asyncio
import contextvars
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Protocol

import httpx

from faultbed.core.errors import FaultbedError, UnsupportedInSimulation
from faultbed.runtime.context import CURRENT_PROCESS
from faultbed.runtime.process import crash_current_process

if TYPE_CHECKING:
    from faultbed.sim import Sim

Handler = Callable[[httpx.Request], Awaitable[httpx.Response]]


class UnroutedRequest(FaultbedError):
    """An HTTP request inside a simulation had no registered target."""


class HttpTarget(Protocol):
    def start(self, request: httpx.Request) -> asyncio.Future[httpx.Response]:
        """Begin serving ``request`` independently of the caller; resolve with the response."""
        ...


class _HandlerTarget:
    def __init__(self, sim: Sim, handler: Handler, name: str) -> None:
        self._sim = sim
        self._handler = handler
        self.name = name

    def start(self, request: httpx.Request) -> asyncio.Future[httpx.Response]:
        loop = self._sim.loop
        fut: asyncio.Future[httpx.Response] = loop.create_future()

        label = f"serve:{self.name}"
        self._sim.work_started(label)  # server work counts until it finishes

        async def serve() -> None:
            try:
                response = await self._handler(request)
                await response.aread()
            except Exception as exc:
                loop.record("http.handler_error", host=self.name, exception=type(exc).__name__)
                response = httpx.Response(500, text=f"handler error: {type(exc).__name__}")
            finally:
                self._sim.work_finished(label)
            if not fut.done():
                fut.set_result(response)

        # A fresh context: the external service belongs to no simulated process.
        loop.create_task(serve(), context=contextvars.Context())
        return fut


class _NullPool:
    """Stands in for httpcore's pool in transports created during a run."""

    async def __aenter__(self) -> _NullPool:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def aclose(self) -> None:
        return None

    def __enter__(self) -> _NullPool:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def close(self) -> None:
        return None


def _light_init(transport: Any, *args: Any, **kwargs: Any) -> None:
    transport._pool = _NullPool()


def _http_modules() -> list[Any]:
    modules: list[Any] = [httpx]
    try:
        import httpx2

        modules.append(httpx2)
    except ImportError:
        pass
    return modules


async def _to_httpx(request: Any) -> httpx.Request:
    """An httpx2 (or other httpx-compatible) request as a plain httpx.Request."""
    body = await request.aread()
    return httpx.Request(
        request.method,
        str(request.url),
        headers=list(request.headers.multi_items()),
        content=body,
        extensions=dict(request.extensions),
    )


class HttpRouter:
    def __init__(self, sim: Sim) -> None:
        self._sim = sim
        self._routes: dict[str, Any] = {}
        self._originals: list[tuple[type[Any], str, Any]] = []

    # -- configuration ---------------------------------------------------------------------

    def route(self, host: str, target: HttpTarget | Handler) -> None:
        """Send requests for ``host`` (``"api.stripe.com"`` or a URL) to ``target``."""
        host = httpx.URL(host).host if "://" in host else host
        if hasattr(target, "start"):
            self._routes[host] = target
        else:
            self._routes[host] = _HandlerTarget(self._sim, target, host)

    def hosts(self) -> list[str]:
        return sorted(self._routes)

    # -- patching httpx --------------------------------------------------------------------

    def install(self) -> None:
        """Route every httpx-family default transport: ``httpx`` and, if installed, its fork
        ``httpx2`` (used by the OpenAI and Anthropic SDKs since late 2026)."""
        for module in _http_modules():
            self._install_module(module)

    def _install_module(self, module: Any) -> None:
        router = self
        native = module is httpx

        async def handle_async_request(transport: Any, request: Any) -> Any:
            if native:
                return await router.handle(request)
            converted = await _to_httpx(request)
            response = await router.handle(converted)
            return module.Response(
                response.status_code,
                headers=list(response.headers.multi_items()),
                content=response.content,
                request=request,
            )

        def handle_request(transport: Any, request: Any) -> Any:
            raise UnsupportedInSimulation(
                f"synchronous {module.__name__} request to {request.url} inside a simulation: "
                f"simulated services are async. Use {module.__name__}.AsyncClient."
            )

        for cls, name, fn in (
            (module.AsyncHTTPTransport, "handle_async_request", handle_async_request),
            (module.HTTPTransport, "handle_request", handle_request),
            (module.AsyncHTTPTransport, "__init__", _light_init),
            (module.HTTPTransport, "__init__", _light_init),
        ):
            self._originals.append((cls, name, cls.__dict__[name]))
            setattr(cls, name, fn)

    def uninstall(self) -> None:
        while self._originals:
            cls, name, original = self._originals.pop()
            setattr(cls, name, original)

    # -- one request -----------------------------------------------------------------------

    async def handle(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        target = self._routes.get(host)
        if target is None:
            self._sim._record_failure(
                "config", f"unrouted HTTP request: {request.method} {request.url}"
            )
            raise UnroutedRequest(
                f"{request.method} {request.url}: no simulated target for host {host!r}. "
                f"Register one with sim.http.route({host!r}, ...). Known: {self.hosts()}"
            )
        timeout = (request.extensions.get("timeout") or {}).get("read")
        if timeout is None:
            return await self._exchange(host, target, request)
        try:
            async with asyncio.timeout(timeout):
                return await self._exchange(host, target, request)
        except TimeoutError:
            self._sim.loop.record("http.client_timeout", host=host, timeout=timeout)
            raise httpx.ReadTimeout(
                f"{request.method} {request.url}: no response within {timeout} virtual seconds",
                request=request,
            ) from None

    async def _exchange(
        self, host: str, target: HttpTarget, request: httpx.Request
    ) -> httpx.Response:
        sim = self._sim
        faults = sim.faults.http
        kind = f"http.{host}"
        choices = sim.choices
        label = f"io:{kind}"
        owner = sim.io_begin(label)
        try:
            await asyncio.sleep(choices.latency(f"{kind}.latency", faults.latency))
            in_process = CURRENT_PROCESS.get() is not None
            if in_process and choices.chance(
                f"{kind}.crash_before_effect", faults.crash_before_effect
            ):
                sim.loop.record("fault.crash_before_effect", op=kind)
                await crash_current_process(faults.crash_mode)
            if choices.chance(f"{kind}.error_5xx", faults.error_5xx):
                sim.loop.record("fault.http_5xx", host=host)
                response = httpx.Response(503, text="service unavailable (injected)")
            else:
                # Shielded: a client timeout or crash must not cancel the server's work.
                response = await asyncio.shield(target.start(request))
            caller = CURRENT_PROCESS.get()
            sim.loop.record(
                "http.request",
                host=host,
                method=request.method,
                path=request.url.path,
                status=response.status_code,
                process=caller.name if caller is not None else None,
            )
            sim.mark_dirty()
            if in_process and choices.chance(
                f"{kind}.crash_after_effect", faults.crash_after_effect
            ):
                sim.loop.record("fault.crash_after_effect", op=kind)
                await crash_current_process(faults.crash_mode)
            lost = choices.chance(f"{kind}.response_lost", faults.response_lost)
            await asyncio.sleep(choices.latency(f"{kind}.latency", faults.latency))
            if lost:
                sim.loop.record("fault.response_lost", op=kind)
                raise httpx.RemoteProtocolError(
                    f"{request.method} {request.url}: connection reset after the request was "
                    "processed (injected)",
                    request=request,
                )
            return httpx.Response(
                response.status_code,
                headers=response.headers,
                content=response.content,
                request=request,
            )
        finally:
            sim.io_end(label, owner)
