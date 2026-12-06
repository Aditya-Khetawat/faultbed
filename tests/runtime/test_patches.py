"""Determinism patches and forbidden-API guards (brief §5.3, §5.4, ADR-0002)."""

from __future__ import annotations

import datetime as dt
import gc
import os
import random
import secrets
import socket
import subprocess
import sys
import threading
import time
import uuid
from time import time as captured_time

import pytest

from faultbed import UnsupportedInSimulation
from faultbed.core import realtime
from faultbed.runtime.patches import DEFAULT_EPOCH, MONOTONIC_BASE, DeterminismPatches

EPOCH_DT = dt.datetime.fromtimestamp(DEFAULT_EPOCH, dt.UTC)


def sample() -> dict[str, object]:
    return {
        "random": [random.random() for _ in range(3)],
        "randint": random.randint(0, 10**9),
        "urandom": os.urandom(8).hex(),
        "token": secrets.token_hex(8),
        "randbelow": secrets.randbelow(10**9),
        "uuid4": str(uuid.uuid4()),
        "uuid1": str(uuid.uuid1()),
        "rng_unseeded": random.Random().random(),
        "sysrandom": random.SystemRandom().random(),
    }


def test_virtual_wall_clock_follows_advance_to() -> None:
    with DeterminismPatches(seed=1) as p:
        assert time.time() == DEFAULT_EPOCH
        assert captured_time() == DEFAULT_EPOCH  # captured at import: still patched (C level)
        assert dt.datetime.now(dt.UTC) == EPOCH_DT
        p.advance_to(12.5)
        assert time.time() == DEFAULT_EPOCH + 12.5
        assert time.time_ns() == int(DEFAULT_EPOCH * 10**9) + 12_500_000_000
        assert dt.datetime.now(dt.UTC) == EPOCH_DT + dt.timedelta(seconds=12.5)
        assert dt.date.today() == EPOCH_DT.date() or sys.platform == "win32"
        p.advance_to(86_400 * 3 + 0.001)
        assert dt.datetime.now(dt.UTC) == EPOCH_DT + dt.timedelta(days=3, milliseconds=1)
    assert abs(time.time() - DEFAULT_EPOCH) > 3600  # restored


def test_virtual_monotonic_clocks() -> None:
    with DeterminismPatches(seed=1) as p:
        assert time.monotonic() == MONOTONIC_BASE
        assert time.perf_counter() == MONOTONIC_BASE
        p.advance_to(2.25)
        assert time.monotonic() == MONOTONIC_BASE + 2.25
        assert time.perf_counter_ns() == int((MONOTONIC_BASE + 2.25) * 10**9)
        assert time.monotonic_ns() == int((MONOTONIC_BASE + 2.25) * 10**9)
        with realtime.suspended():
            assert time.perf_counter() != MONOTONIC_BASE + 2.25
    assert time.monotonic() != MONOTONIC_BASE + 2.25


def test_randomness_is_seeded_and_restored() -> None:
    before = random.getstate()
    with DeterminismPatches(seed=7):
        a = sample()
    assert random.getstate() == before
    with DeterminismPatches(seed=7):
        b = sample()
    with DeterminismPatches(seed=8):
        c = sample()
    assert a == b
    assert all(a[k] != c[k] for k in a)


def test_getpid_follows_the_pid_function() -> None:
    real = os.getpid()
    pids = iter([101, 102])
    with DeterminismPatches(seed=0, pid=lambda: next(pids)):
        assert os.getpid() == 101
        assert os.getpid() == 102
    assert os.getpid() == real


def test_gc_is_disabled_inside_and_restored() -> None:
    assert gc.isenabled()
    with DeterminismPatches(seed=0):
        assert not gc.isenabled()
    assert gc.isenabled()


def test_everything_is_restored_exactly() -> None:
    originals = (
        os.urandom,
        os.getpid,
        time.monotonic,
        time.perf_counter,
        time.sleep,
        socket.create_connection,
        socket.socket.connect,
        threading.Thread.start,
        subprocess.Popen.__init__,
        uuid.getnode,
        random.Random.seed,
        os.system,
    )
    with DeterminismPatches(seed=0):
        pass
    assert originals == (
        os.urandom,
        os.getpid,
        time.monotonic,
        time.perf_counter,
        time.sleep,
        socket.create_connection,
        socket.socket.connect,
        threading.Thread.start,
        subprocess.Popen.__init__,
        uuid.getnode,
        random.Random.seed,
        os.system,
    )


def test_patches_do_not_nest() -> None:
    with DeterminismPatches(seed=0), pytest.raises(RuntimeError, match="already active"):  # noqa: SIM117
        with DeterminismPatches(seed=1):
            pass


@pytest.mark.parametrize(
    ("name", "call"),
    [
        ("socket.create_connection", lambda: socket.create_connection(("example.com", 80))),
        ("socket.getaddrinfo", lambda: socket.getaddrinfo("example.com", 80)),
        ("socket.connect", lambda: socket.socket().connect(("example.com", 80))),
        ("threading.Thread.start", lambda: threading.Thread(target=print).start()),
        ("subprocess", lambda: subprocess.run(["echo", "hi"], check=False)),
        # The guard raises before any shell runs; this only checks that os.system is blocked.
        ("os.system", lambda: os.system("echo hi")),
        ("time.sleep", lambda: time.sleep(1)),
    ],
)
def test_forbidden_apis_fail_loudly(name: str, call: object) -> None:
    with DeterminismPatches(seed=0), pytest.raises(UnsupportedInSimulation, match=name):
        call()  # type: ignore[operator]


def test_time_sleep_zero_is_allowed() -> None:
    with DeterminismPatches(seed=0):
        time.sleep(0)


def test_guards_can_be_disabled() -> None:
    with DeterminismPatches(seed=0, guards=False):
        time.sleep(0.001)


def test_anyio_worker_threads_run_inline() -> None:
    import anyio.to_thread

    from faultbed import simulate

    async def main(sim: object) -> list[object]:
        def blocking(x: int) -> int:
            return x * 2

        return [await anyio.to_thread.run_sync(blocking, 21)]

    result = simulate(main)  # type: ignore[arg-type]
    assert result.ok, result.failure
    assert result.value == [42]


def test_fastapi_sync_endpoints_run_inline() -> None:
    from fastapi import FastAPI

    from faultbed import Sim, simulate

    app = FastAPI()

    @app.get("/sync")
    def sync_endpoint() -> dict[str, str]:  # FastAPI runs this via anyio.to_thread
        return {"ok": "yes"}

    async def main(sim: Sim) -> object:
        api = sim.asgi(app)
        async with api.client() as client:
            return (await client.get("/sync")).json()

    result = simulate(main)
    assert result.ok, result.failure
    assert result.value == {"ok": "yes"}
