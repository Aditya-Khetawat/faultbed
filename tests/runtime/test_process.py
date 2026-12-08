"""Simulated processes: task ownership, kill -9 vs graceful crash, restart (brief §5.5)."""

from __future__ import annotations

import asyncio
import os
from typing import Any

from faultbed import LatencyDist, Sim, SimResult, simulate
from faultbed.core.choices import SeededChoices
from faultbed.runtime.process import crash_current_process

FAST_RESTART = LatencyDist.fixed(1.0)


def events(result: SimResult, kind: str) -> list[dict[str, Any]]:
    return [e for e in result.trace.events if e["kind"] == kind]


def test_tasks_spawned_by_a_process_are_owned_by_it() -> None:
    async def main(sim: Sim) -> list[str]:
        async def server() -> None:
            async def handler() -> None:
                await asyncio.sleep(100)

            asyncio.create_task(handler(), name="handler")  # noqa: RUF006 - owned by the process
            await asyncio.sleep(100)

        p = sim.process("api", server)
        await asyncio.sleep(1)
        return sorted(t.get_name() for t in p.tasks)

    result = simulate(main)
    assert result.ok, result.failure
    assert result.value == ["api#1", "handler"]
    owners = [(e["task"], e["process"]) for e in events(result, "task.create")]
    # asyncio.create_task(name=...) renames after creation, so the trace has loop names.
    assert owners[0] == ("task-1", None)  # main belongs to no process
    assert [o for _, o in owners].count("api") == 2  # root + handler


def test_kill_drops_tasks_without_running_cleanup_and_restarts() -> None:
    log: list[str] = []

    async def main(sim: Sim) -> list[str]:
        durable = {"boots": 0}

        async def worker() -> None:
            durable["boots"] += 1
            log.append(f"boot {durable['boots']} at {sim.now} pid {os.getpid()}")
            try:
                await asyncio.sleep(100)
            finally:
                log.append("cleanup")  # must not run on kill -9

        p = sim.process("worker", worker, restart_delay=FAST_RESTART)
        await asyncio.sleep(5)
        p.crash(mode="kill")
        await asyncio.sleep(0.5)
        assert not p.running
        await asyncio.sleep(1)
        assert p.running
        return list(log)  # snapshot: teardown later cancels incarnation 2 (gracefully)

    result = simulate(main)
    assert result.ok, result.failure
    assert result.value == ["boot 1 at 0.0 pid 100", "boot 2 at 6.0 pid 101"]
    assert [e["mode"] for e in events(result, "process.crash")] == ["kill"]
    assert [e["incarnation"] for e in events(result, "process.start")] == [1, 2]


def test_graceful_crash_runs_cleanup() -> None:
    log: list[str] = []

    async def main(sim: Sim) -> None:
        async def worker() -> None:
            try:
                await asyncio.sleep(100)
            finally:
                log.append(f"cleanup at {sim.now}")

        p = sim.process("worker", worker, restart_delay=FAST_RESTART)
        await asyncio.sleep(2)
        p.crash(mode="graceful", restart=False)
        await asyncio.sleep(3)
        assert not p.running

    result = simulate(main)
    assert result.ok, result.failure
    assert log == ["cleanup at 2.0"]


def test_crash_from_inside_stops_execution_at_that_point() -> None:
    log: list[str] = []

    async def main(sim: Sim) -> None:
        async def worker() -> None:
            log.append("before effect")
            await crash_current_process()
            log.append("after crash point")  # never runs

        sim.process("worker", worker, restart_delay=LatencyDist.fixed(10))
        await asyncio.sleep(5)

    result = simulate(main)
    assert result.ok, result.failure
    assert log == ["before effect"]


def test_timers_and_callbacks_of_a_killed_process_never_fire() -> None:
    fired: list[str] = []

    async def main(sim: Sim) -> None:
        async def worker() -> None:
            loop = asyncio.get_running_loop()
            loop.call_later(3, fired.append, "timer")
            await asyncio.sleep(100)

        p = sim.process("worker", worker)
        await asyncio.sleep(1)
        p.crash(mode="kill", restart=False)
        await asyncio.sleep(10)

    result = simulate(main)
    assert result.ok, result.failure
    assert fired == []


def test_process_error_is_a_failure() -> None:
    async def main(sim: Sim) -> None:
        async def worker() -> None:
            await asyncio.sleep(1)
            raise ValueError("handler bug")

        sim.process("worker", worker)
        await asyncio.sleep(5)

    result = simulate(main)
    assert not result.ok
    assert result.failure is not None
    assert result.failure.kind == "process_error"
    assert "handler bug" in result.failure.message


def test_restart_delay_comes_from_choices_and_replays() -> None:
    async def main(sim: Sim) -> float:
        starts: list[float] = []

        async def worker() -> None:
            starts.append(sim.now)
            await asyncio.sleep(1000)

        p = sim.process("worker", worker, restart_delay=LatencyDist.uniform(1, 10, steps=10))
        await asyncio.sleep(1)
        p.crash()
        await asyncio.sleep(20)
        return starts[1] - starts[0]

    delays = {simulate(main, seed=s).value for s in range(30)}
    assert len(delays) > 3
    a = Sim(SeededChoices(5)).run(main)
    b = Sim.replay_choices(a.choices, main)
    assert b.value == a.value
    assert b.trace_hash == a.trace_hash


def test_kill_mid_batch_stops_the_dead_process_callbacks_already_queued() -> None:
    log: list[str] = []

    async def main(sim: Sim) -> None:
        async def worker() -> None:
            async def a() -> None:
                await asyncio.sleep(1)
                log.append("a crashes the process")
                await crash_current_process()

            async def b() -> None:
                await asyncio.sleep(1)  # same deadline: queued in the same batch as a
                log.append("b ran after the kill")

            await asyncio.gather(a(), b())

        sim.process("w", worker, restart_delay=LatencyDist.fixed(100))
        await asyncio.sleep(5)

    result = simulate(main)
    assert result.ok, result.failure
    assert log == ["a crashes the process"]


def test_eager_tasks_are_named_owned_and_killed_with_their_process() -> None:
    log: list[str] = []

    async def main(sim: Sim) -> list[str]:
        async def worker() -> None:
            loop = asyncio.get_running_loop()

            async def child() -> None:
                try:
                    await asyncio.sleep(100)
                finally:
                    log.append("child cleanup")  # must not run on kill -9

            task = asyncio.eager_task_factory(loop, child())
            log.append(task.get_name())
            await asyncio.sleep(100)

        p = sim.process("w", worker)
        await asyncio.sleep(1)
        owned = sorted(t.get_name() for t in p.tasks)
        p.crash(mode="kill", restart=False)
        await asyncio.sleep(1)
        return [*owned, "|", *log]  # snapshot inside the run: zombies are closed after it

    result = simulate(main)
    assert result.ok, result.failure
    # owned by the process, a deterministic name, and no cleanup ran during the run
    assert result.value == ["task-2", "w#1", "|", "task-2"]
    eager = [e for e in result.trace.events if e["kind"] == "task.create" and e.get("eager")]
    assert [(e["task"], e["process"]) for e in eager] == [("task-2", "w")]
