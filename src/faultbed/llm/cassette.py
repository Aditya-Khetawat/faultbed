"""LLM and tool cassettes: record HTTP exchanges once, replay them offline (brief §5.7).

Record outside a simulation, against a real or local API::

    with faultbed.llm.recording("cassettes/refunds.json", hosts=["api.openai.com"]):
        await run_agent(openai.AsyncOpenAI())

Replay inside a simulation, as a route for the API's host::

    cassette = faultbed.llm.Cassette.load("cassettes/refunds.json", mode="strict")
    sim.http.route("api.openai.com", cassette)

Requests match on method + URL + canonical JSON body (sorted keys; ``volatile`` fields
removed) + the occurrence index among identical requests. A response is served after its
recorded latency in *virtual* time; streamed (SSE) responses keep their raw chunks.

Modes: ``"strict"`` (a miss fails the run), ``"replay"`` (a miss goes to ``fallback``,
typically a :class:`~faultbed.llm.scripted.ScriptedModel`, so faults can take the agent off
the recorded path), ``"record"`` (outside a simulation: everything is fetched and saved).

The recording context manager patches the default transports of ``httpx`` and ``httpx2``
(the OpenAI and Anthropic SDKs use httpx2), the same way the simulation's router does.
"""

from __future__ import annotations

import asyncio
import base64
import contextvars
import copy
import hashlib
import json
import time
import weakref
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import httpx

from faultbed.core.errors import FaultbedError

FORMAT_VERSION = 1
Mode = Literal["replay", "strict", "record"]
Fallback = Callable[[httpx.Request], Awaitable[httpx.Response]]
#: Response headers worth keeping; the rest (dates, request ids, cookies) only add noise.
KEPT_HEADERS = ("content-type",)


class CassetteMiss(FaultbedError):
    """A request had no recorded response (and no fallback was configured)."""


def _drop(obj: Any, path: list[str]) -> None:
    if not path or not isinstance(obj, dict):
        return
    if len(path) == 1:
        obj.pop(path[0], None)
    elif path[0] in obj:
        _drop(obj[path[0]], path[1:])


def canonical_body(body: bytes, volatile: tuple[str, ...] = ()) -> str:
    """Sorted-key JSON without volatile fields; non-JSON bodies become a SHA-256 digest."""
    if not body:
        return ""
    try:
        doc = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return "sha256:" + hashlib.sha256(body).hexdigest()
    doc = copy.deepcopy(doc)
    for dotted in volatile:
        _drop(doc, dotted.split("."))
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def request_key(method: str, url: str, body: bytes, volatile: tuple[str, ...] = ()) -> str:
    return f"{method.upper()} {url} {canonical_body(body, volatile)}"


@dataclass
class Interaction:
    method: str
    url: str
    body: str  # canonical body (see canonical_body)
    status: int
    headers: dict[str, str]
    #: Raw response chunks with the gap (seconds) before each one; one chunk if not streamed.
    chunks: list[tuple[float, str]] = field(default_factory=list)
    binary: bool = False

    @property
    def key(self) -> str:
        return f"{self.method} {self.url} {self.body}"

    @property
    def latency(self) -> float:
        return sum(gap for gap, _ in self.chunks)

    def content(self) -> bytes:
        if self.binary:
            return b"".join(base64.b64decode(c) for _, c in self.chunks)
        return "".join(c for _, c in self.chunks).encode("utf-8")

    def to_dict(self) -> dict[str, Any]:
        return {
            "request": {"method": self.method, "url": self.url, "body": self.body},
            "response": {
                "status": self.status,
                "headers": self.headers,
                "binary": self.binary,
                "chunks": [[round(g, 4), c] for g, c in self.chunks],
            },
        }

    @classmethod
    def from_dict(cls, doc: dict[str, Any]) -> Interaction:
        req, resp = doc["request"], doc["response"]
        return cls(
            method=req["method"],
            url=req["url"],
            body=req["body"],
            status=resp["status"],
            headers=resp.get("headers", {}),
            chunks=[(float(g), c) for g, c in resp["chunks"]],
            binary=resp.get("binary", False),
        )


class Cassette:
    """Recorded exchanges, usable as a simulation route target (see the module doc)."""

    def __init__(
        self,
        interactions: list[Interaction] | None = None,
        *,
        path: Path | None = None,
        mode: Mode = "strict",
        volatile: tuple[str, ...] = (),
        fallback: Fallback | None = None,
    ) -> None:
        self.interactions = list(interactions or [])
        self.path = path
        self.mode = mode
        self.volatile = tuple(volatile)
        self.fallback = fallback
        self.misses: list[str] = []
        self._served: dict[str, int] = {}
        self._sim: weakref.ref[Any] | None = None

    # -- files ---------------------------------------------------------------------------

    @classmethod
    def load(
        cls,
        path: str | Path,
        *,
        mode: Mode = "strict",
        volatile: tuple[str, ...] | None = None,
        fallback: Fallback | None = None,
    ) -> Cassette:
        path = Path(path)
        doc = json.loads(path.read_text(encoding="utf-8"))
        if doc.get("version") != FORMAT_VERSION:
            raise ValueError(f"{path}: unsupported cassette version {doc.get('version')!r}")
        return cls(
            [Interaction.from_dict(d) for d in doc["interactions"]],
            path=path,
            mode=mode,
            volatile=tuple(doc.get("volatile", ())) if volatile is None else volatile,
            fallback=fallback,
        )

    def save(self, path: str | Path | None = None) -> Path:
        target = Path(path or self.path or "cassette.json")
        target.parent.mkdir(parents=True, exist_ok=True)
        doc = {
            "version": FORMAT_VERSION,
            "volatile": list(self.volatile),
            "interactions": [i.to_dict() for i in self.interactions],
        }
        target.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        return target

    # -- lookup ----------------------------------------------------------------------------

    def reset(self) -> None:
        """Forget which recordings were served (each simulation run starts fresh)."""
        self._served.clear()
        self.misses.clear()

    def find(self, method: str, url: str, body: bytes) -> Interaction | None:
        key = request_key(method, url, body, self.volatile)
        n = self._served.get(key, 0)
        matches = [i for i in self.interactions if i.key == key]
        if n >= len(matches):
            return None
        self._served[key] = n + 1
        return matches[n]

    # -- simulation route target -------------------------------------------------------------

    def start(self, request: httpx.Request) -> asyncio.Future[httpx.Response]:
        """Serve ``request`` in a simulation: the recorded response after its latency."""
        from faultbed.sim import current_sim

        sim = current_sim()
        if self.mode == "record":
            raise CassetteMiss("record mode is for use outside a simulation (see recording())")
        if self._sim is None or self._sim() is not sim:
            # A cassette is loaded once and reused by many runs: each run starts fresh.
            self.reset()
            self._sim = weakref.ref(sim)
        loop = sim.loop
        fut: asyncio.Future[httpx.Response] = loop.create_future()
        interaction = self.find(request.method, str(request.url), request.content)
        sim.work_started(f"serve:cassette:{request.url.host}")

        async def serve() -> None:
            try:
                if interaction is not None:
                    loop.record("cassette.hit", url=str(request.url), status=interaction.status)
                    await asyncio.sleep(interaction.latency)
                    response = httpx.Response(
                        interaction.status,
                        headers=interaction.headers,
                        content=interaction.content(),
                    )
                elif self.mode == "replay" and self.fallback is not None:
                    loop.record("cassette.miss", url=str(request.url), fallback=True)
                    response = await self.fallback(request)
                    await response.aread()
                else:
                    loop.record("cassette.miss", url=str(request.url), fallback=False)
                    key = request_key(
                        request.method, str(request.url), request.content, self.volatile
                    )
                    self.misses.append(key)
                    sim._record_failure(
                        "config",
                        f"cassette miss ({self.mode} mode): {request.method} {request.url}; "
                        "the agent left the recorded path. Use mode='replay' with a "
                        "ScriptedModel fallback to explore beyond the recording.",
                    )
                    response = httpx.Response(599, text="cassette miss")
                    sim.loop.stop()
            finally:
                sim.work_finished(f"serve:cassette:{request.url.host}")
            if not fut.done():
                fut.set_result(response)

        loop.create_task(serve(), context=contextvars.Context())
        return fut


class CassetteTransport(httpx.AsyncBaseTransport):
    """An httpx transport serving a cassette directly, streamed with the recorded gaps.

    For clients you construct yourself (``httpx.AsyncClient(transport=...)``), inside or
    outside a simulation. Inside a simulation the gaps are virtual time.
    """

    def __init__(self, cassette: Cassette) -> None:
        self.cassette = cassette

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = await request.aread()
        interaction = self.cassette.find(request.method, str(request.url), body)
        if interaction is None:
            if self.cassette.mode == "replay" and self.cassette.fallback is not None:
                return await self.cassette.fallback(request)
            raise CassetteMiss(f"no recorded response for {request.method} {request.url}")
        return httpx.Response(
            interaction.status,
            headers=interaction.headers,
            stream=_GappedStream(interaction),
            request=request,
        )


class _GappedStream(httpx.AsyncByteStream):
    def __init__(self, interaction: Interaction) -> None:
        self._interaction = interaction

    async def __aiter__(self) -> Any:
        for gap, chunk in self._interaction.chunks:
            if gap > 0:
                await asyncio.sleep(gap)
            yield base64.b64decode(chunk) if self._interaction.binary else chunk.encode("utf-8")


# -- recording ---------------------------------------------------------------------------


@contextmanager
def recording(
    path: str | Path,
    *,
    hosts: list[str] | None = None,
    volatile: tuple[str, ...] = (),
    upstream: Fallback | None = None,
) -> Iterator[Cassette]:
    """Record every httpx/httpx2 request (to ``hosts``, if given) into a cassette file.

    Requests go to the real network through the original transports, or to ``upstream``
    (an async handler, for example a ScriptedModel, to build fixture cassettes offline).
    Not for use inside a simulation.
    """
    from faultbed.io.http_router import _http_modules, _to_httpx

    cassette = Cassette(path=Path(path), mode="record", volatile=volatile)
    originals: list[tuple[type[Any], Any]] = []

    def wrap(module: Any, original: Any) -> Any:
        native = module is httpx

        async def handle_async_request(transport: Any, request: Any) -> Any:
            plain = request if native else await _to_httpx(request)
            body = await plain.aread()
            if hosts is not None and plain.url.host not in hosts:
                return await original(transport, request)
            started = time.perf_counter()
            chunks: list[tuple[float, str]] = []
            binary = False
            if upstream is not None:
                response = await upstream(plain)
                raw = await response.aread()
                status, headers = response.status_code, response.headers
                pieces = [(time.perf_counter() - started, raw)]
            else:
                real = await original(transport, request)
                status, headers = real.status_code, real.headers
                pieces = []
                last = started
                async for part in real.aiter_raw():
                    now = time.perf_counter()
                    pieces.append((now - last, part))
                    last = now
                await real.aclose()
            for gap, part in pieces:
                try:
                    text = part.decode("utf-8")
                except UnicodeDecodeError:
                    binary = True
                    break
                chunks.append((gap, text))
            if binary:
                chunks = [(g, base64.b64encode(p).decode("ascii")) for g, p in pieces]
            kept = {k: v for k, v in headers.items() if k.lower() in KEPT_HEADERS}
            cassette.interactions.append(
                Interaction(
                    method=plain.method.upper(),
                    url=str(plain.url),
                    body=canonical_body(body, volatile),
                    status=status,
                    headers=kept,
                    chunks=chunks or [(time.perf_counter() - started, "")],
                    binary=binary,
                )
            )
            content = b"".join(p for _, p in pieces)
            return module.Response(status, headers=kept, content=content, request=request)

        return handle_async_request

    for module in _http_modules():
        cls = module.AsyncHTTPTransport
        original = cls.__dict__["handle_async_request"]
        originals.append((cls, original))
        cls.handle_async_request = wrap(module, original)
    try:
        yield cassette
    finally:
        for cls, original in reversed(originals):
            cls.handle_async_request = original
        cassette.save()
