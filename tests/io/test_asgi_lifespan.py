"""ASGI lifespan on simulated workers: startup before serving, shutdown on graceful stops."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

import httpx
from fastapi import FastAPI, Request

from faultbed import Sim, check_determinism, simulate

if TYPE_CHECKING:
    from collections.abc import AsyncIterator


def lifespan_events(result: Any) -> list[tuple[int, str, str]]:
    return [
        (e["worker"], e["phase"], e["outcome"])
        for e in result.trace.events
        if e["kind"] == "asgi.lifespan"
    ]


def make_app(sim: Sim, log: list[str]) -> FastAPI:
    """An app that opens a 'pool' at startup (simulated I/O, so it takes virtual time)."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[dict[str, Any]]:
        await sim.kv.set("pool", "open")
        log.append(f"startup t={sim.now:.3f}")
        yield {"pool": "pool-1"}
        log.append("shutdown")

    app = FastAPI(lifespan=lifespan)

    @app.get("/pool")
    async def pool(request: Request) -> dict[str, Any]:
        return {"pool": request.state.pool, "t": sim.now}

    return app


async def get(api: Any, path: str) -> Any:
    async with api.client() as client:
        try:
            return (await client.get(path)).json()
        except httpx.HTTPError as exc:
            return type(exc).__name__


def test_requests_wait_for_startup_and_see_lifespan_state() -> None:
    log: list[str] = []

    async def main(sim: Sim) -> Any:
        api = sim.asgi(lambda: make_app(sim, log), workers=1)
        return await get(api, "/pool")  # sent at t=0, before startup has finished

    result = simulate(main, seed=0)
    assert result.ok, result.failure
    assert result.value["pool"] == "pool-1"
    startup_time = float(log[0].split("=")[1])
    assert startup_time > 0
    assert result.value["t"] >= startup_time
    # The end of the run stops the server gracefully, so shutdown runs.
    assert log == [log[0], "shutdown"]
    assert lifespan_events(result) == [
        (0, "startup", "complete"),
        (0, "shutdown", "sent"),
        (0, "shutdown", "complete"),
    ]


def test_kill_skips_shutdown_graceful_runs_it_and_restarts_run_startup_again() -> None:
    log: list[str] = []

    async def main(sim: Sim) -> list[Any]:
        api = sim.asgi(lambda: make_app(sim, log), workers=1)
        out = [await get(api, "/pool")]
        api.workers[0].crash(mode="kill")
        await asyncio.sleep(10)  # past the restart delay
        out.append(await get(api, "/pool"))
        api.workers[0].crash(mode="graceful", restart=False)
        await asyncio.sleep(1)
        return out

    result = simulate(main, seed=3)
    assert result.ok, result.failure
    assert [r["pool"] for r in result.value] == ["pool-1", "pool-1"]
    assert [entry.split(" ")[0] for entry in log] == ["startup", "startup", "shutdown"]
    assert [phase for _, phase, outcome in lifespan_events(result) if outcome != "sent"] == [
        "startup",
        "startup",
        "shutdown",
    ]


def test_failed_startup_is_a_process_error_and_refuses_requests() -> None:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        raise RuntimeError("cannot reach the database")
        yield

    async def main(sim: Sim) -> Any:
        api = sim.asgi(FastAPI(lifespan=lifespan), workers=1)
        return await get(api, "/")

    result = simulate(main)
    assert result.failure is not None
    assert result.failure.kind == "process_error"
    assert "lifespan startup failed" in result.failure.message
    assert "cannot reach the database" in result.failure.message
    assert (0, "startup", "failed") in lifespan_events(result)


async def http_only_app(scope: dict[str, Any], receive: Any, send: Any) -> None:
    assert scope["type"] == "http", "lifespan is not supported"
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b'"ok"'})


def test_app_without_lifespan_support_is_served_in_auto_mode() -> None:
    async def main(sim: Sim) -> Any:
        return await get(sim.asgi(http_only_app), "/")

    result = simulate(main)
    assert result.ok, result.failure
    assert result.value == "ok"
    assert lifespan_events(result) == [(0, "startup", "unsupported")]


def test_lifespan_on_requires_support() -> None:
    async def main(sim: Sim) -> Any:
        return await get(sim.asgi(http_only_app, lifespan="on"), "/")

    result = simulate(main)
    assert result.failure is not None
    assert "does not support the ASGI lifespan protocol" in result.failure.message


def test_lifespan_off_skips_startup_and_shutdown() -> None:
    log: list[str] = []

    async def main(sim: Sim) -> Any:
        app = FastAPI(lifespan=make_app(sim, log).router.lifespan_context)
        app.get("/")(lambda: "ok")
        return await get(sim.asgi(app, lifespan="off"), "/")

    result = simulate(main)
    assert result.ok, result.failure
    assert result.value == "ok"
    assert log == []
    assert lifespan_events(result) == []


def test_lifespan_runs_are_deterministic() -> None:
    async def main(sim: Sim) -> None:
        api = sim.asgi(lambda: make_app(sim, []), workers=2)
        await asyncio.gather(*(get(api, "/pool") for _ in range(4)))
        api.workers[1].crash(mode="graceful")
        await asyncio.gather(*(get(api, "/pool") for _ in range(4)))

    assert check_determinism(main, runs=30).ok
