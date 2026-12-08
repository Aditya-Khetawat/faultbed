"""M0 spike tests for SimEventLoop: virtual time, FIFO order, determinism, speed."""

from __future__ import annotations

import asyncio
import contextvars
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from faultbed import SimulationDeadlock, UnsupportedInSimulation
from faultbed.runtime.loop import SimEventLoop

REPO = Path(__file__).resolve().parents[2]
TOY = REPO / "examples" / "toy" / "toy_program.py"


def run_sim[T](coro_fn: object) -> tuple[T, SimEventLoop]:
    loop = SimEventLoop()
    try:
        result = loop.run_until_complete(coro_fn())  # type: ignore[operator]
    finally:
        loop.close()
    return result, loop


def load_toy() -> object:
    import importlib.util

    spec = importlib.util.spec_from_file_location("toy_program", TOY)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- virtual time -------------------------------------------------------------------------


def test_sleep_advances_virtual_time_without_waiting() -> None:
    async def main() -> float:
        loop = asyncio.get_running_loop()
        start = loop.time()
        await asyncio.sleep(300)
        return loop.time() - start

    elapsed, _ = run_sim(main)
    assert elapsed == 300


# Wall-clock budget: flaky under coverage on slow runners, so CI runs it in the perf job.
@pytest.mark.perf
def test_sleep_300_takes_under_half_a_wall_second() -> None:
    async def main() -> None:
        await asyncio.sleep(300)

    wall = time.perf_counter()
    run_sim(main)
    assert time.perf_counter() - wall < 0.5


def test_gather_finishes_at_the_longest_sleep() -> None:
    async def main() -> list[float]:
        loop = asyncio.get_running_loop()

        async def nap(d: float) -> float:
            await asyncio.sleep(d)
            return loop.time()

        return await asyncio.gather(nap(3), nap(1), nap(2))

    result, loop = run_sim(main)
    assert result == [3, 1, 2]
    assert loop.time() == 3


def test_cancelled_timer_does_not_move_the_clock() -> None:
    async def main() -> float:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.sleep(100), timeout=5)
        return asyncio.get_running_loop().time()

    t, loop = run_sim(main)
    assert t == 5
    assert loop.time() == 5  # the 100 s timer was cancelled; the clock never jumped to it


def test_asyncio_run_accepts_sim_loop_factory() -> None:
    async def main() -> float:
        await asyncio.sleep(42)
        return asyncio.get_running_loop().time()

    assert asyncio.run(main(), loop_factory=SimEventLoop) == 42


# --- ordering (ADR-0001) ------------------------------------------------------------------


def test_timers_with_equal_deadline_fire_in_insertion_order() -> None:
    async def main() -> list[int]:
        loop = asyncio.get_running_loop()
        order: list[int] = []
        for i in range(50):
            loop.call_at(10.0, order.append, i)
        await asyncio.sleep(11)
        return order

    order, _ = run_sim(main)
    assert order == list(range(50))


def test_callbacks_scheduled_during_an_iteration_run_in_the_next_one() -> None:
    log: list[str] = []

    async def main() -> None:
        loop = asyncio.get_running_loop()

        def a() -> None:
            log.append("a")
            loop.call_soon(log.append, "a-child")

        loop.call_soon(a)
        loop.call_soon(log.append, "b")
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    run_sim(main)
    assert log == ["a", "b", "a-child"]


async def _zero_delay_program(log: list[str]) -> None:
    """Uses only zero-delay primitives, so real asyncio's order is fully determined."""
    ev = asyncio.Event()
    q: asyncio.Queue[int] = asyncio.Queue(maxsize=2)
    lock = asyncio.Lock()

    async def waiter(n: int) -> None:
        log.append(f"wait{n}")
        await ev.wait()
        log.append(f"woke{n}")
        async with lock:
            log.append(f"lock{n}")
            await asyncio.sleep(0)
            log.append(f"unlock{n}")

    async def producer() -> None:
        for i in range(5):
            await q.put(i)
            log.append(f"put{i}")

    async def consumer() -> None:
        for _ in range(5):
            i = await q.get()
            log.append(f"get{i}")
            await asyncio.sleep(0)

    async def setter() -> None:
        await asyncio.sleep(0)
        log.append("set")
        ev.set()

    await asyncio.gather(waiter(1), waiter(2), producer(), consumer(), setter(), waiter(3))
    async with asyncio.TaskGroup() as tg:
        for i in range(3):
            tg.create_task(asyncio.sleep(0, result=i))
    log.append("done")


def test_zero_delay_order_matches_real_asyncio() -> None:
    real: list[str] = []
    real_loop = asyncio.new_event_loop()
    try:
        real_loop.run_until_complete(_zero_delay_program(real))
    finally:
        real_loop.close()

    sim: list[str] = []
    loop = SimEventLoop()
    try:
        loop.run_until_complete(_zero_delay_program(sim))
    finally:
        loop.close()

    assert sim == real
    assert len(sim) > 20


def test_contextvars_propagate_into_tasks() -> None:
    var: contextvars.ContextVar[str] = contextvars.ContextVar("var", default="unset")

    async def main() -> str:
        var.set("parent")

        async def child() -> str:
            return var.get()

        return await asyncio.create_task(child())

    result, _ = run_sim(main)
    assert result == "parent"


# --- determinism (M0 acceptance) ----------------------------------------------------------


def test_toy_program_hash_identical_over_1000_runs() -> None:
    toy = load_toy()
    results = {toy.run_once() for _ in range(1000)}  # type: ignore[attr-defined]
    assert len(results) == 1, results
    (result, digest, vtime) = results.pop()
    assert result == sum(range(20))
    assert vtime > 10
    assert len(digest) == 64


def test_toy_program_hash_identical_across_processes_and_hash_seeds() -> None:
    digests = set()
    for hash_seed in ("0", "1", "12345"):
        env = {**os.environ, "PYTHONHASHSEED": hash_seed}
        out = subprocess.run(
            [sys.executable, str(TOY)], capture_output=True, text=True, env=env, check=True
        ).stdout
        digests.add(out.strip())
    assert len(digests) == 1, digests


def test_trace_hash_changes_when_the_program_changes() -> None:
    async def a() -> None:
        await asyncio.sleep(1)

    async def b() -> None:
        await asyncio.sleep(2)

    _, la = run_sim(a)
    _, lb = run_sim(b)
    assert la.trace.hexdigest() != lb.trace.hexdigest()


def test_task_names_are_deterministic_per_loop() -> None:
    async def main() -> list[str]:
        tasks = [asyncio.create_task(asyncio.sleep(0)) for _ in range(3)]
        await asyncio.gather(*tasks)
        return [t.get_name() for t in tasks]

    first, _ = run_sim(main)
    second, _ = run_sim(main)
    assert first == second == ["task-2", "task-3", "task-4"]  # task-1 is main


# --- speed (M0 acceptance) ----------------------------------------------------------------


# Wall-clock budget: meaningless under coverage or tracing, so CI runs it in its own job.
@pytest.mark.perf
def test_ten_virtual_hours_of_sleeps_take_under_one_wall_second() -> None:
    ten_hours = 10 * 3600

    async def heartbeat(period: float) -> int:
        beats = 0
        while asyncio.get_running_loop().time() < ten_hours:
            await asyncio.sleep(period)
            beats += 1
        return beats

    async def main() -> list[int]:
        # One 1 s heartbeat (36,000 sleeps) plus slower background loops.
        return await asyncio.gather(heartbeat(1), heartbeat(7), heartbeat(60), heartbeat(300))

    wall = time.perf_counter()
    beats, loop = run_sim(main)
    elapsed = time.perf_counter() - wall
    assert beats[0] == ten_hours
    assert loop.time() >= ten_hours
    assert elapsed < 1.0, f"10 virtual hours took {elapsed:.3f} s"


# --- failing loudly -----------------------------------------------------------------------


def test_waiting_forever_is_reported_as_a_deadlock() -> None:
    async def main() -> None:
        await asyncio.get_running_loop().create_future()

    with pytest.raises(SimulationDeadlock, match="task-1"):
        run_sim(main)


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("create_connection", (lambda: None, "example.com", 80)),
        ("create_server", (lambda: None, "127.0.0.1", 0)),
        ("getaddrinfo", ("example.com", 80)),
        ("subprocess_exec", (lambda: None, "echo")),
        ("add_reader", (0, lambda: None)),
        ("add_signal_handler", (2, lambda: None)),
        ("sock_connect", (None, ("example.com", 80))),
    ],
)
def test_io_methods_raise_unsupported(method: str, args: tuple[object, ...]) -> None:
    loop = SimEventLoop()
    try:
        with pytest.raises(UnsupportedInSimulation, match=method):
            getattr(loop, method)(*args)
    finally:
        loop.close()


def test_real_executor_is_refused_and_default_executor_runs_inline() -> None:
    import concurrent.futures

    async def main() -> int:
        loop = asyncio.get_running_loop()
        with (
            concurrent.futures.ThreadPoolExecutor() as pool,
            pytest.raises(UnsupportedInSimulation),
        ):
            loop.run_in_executor(pool, sum, [1, 2])
        return await loop.run_in_executor(None, sum, [1, 2, 3])

    result, loop = run_sim(main)
    assert result == 6
    assert any(e["kind"] == "executor.inline" for e in loop.trace.events)


def test_unhandled_callback_exception_goes_to_the_exception_handler() -> None:
    seen: list[str] = []

    async def main() -> None:
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda _loop, ctx: seen.append(repr(ctx.get("exception"))))
        loop.call_soon(lambda: 1 / 0)
        await asyncio.sleep(0)

    run_sim(main)
    assert seen == ["ZeroDivisionError('division by zero')"]
