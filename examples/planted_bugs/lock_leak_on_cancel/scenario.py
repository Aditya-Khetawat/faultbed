"""Scenario: two workers build four reports each, serialised by a distributed lock."""

from __future__ import annotations

from types import ModuleType
from typing import Any

from faultbed import Sim, SimConfig, faults

CONFIG = SimConfig(faults=faults.none())
JOBS = {"worker-a": [1, 2, 3, 4], "worker-b": [5, 6, 7, 8]}


def make_main(impl: ModuleType) -> Any:
    async def main(sim: Sim) -> None:
        for name, jobs in JOBS.items():
            sim.process(name, impl.make_worker(sim, name, jobs))

        def every_report_finished() -> bool:
            return all(sim.kv.peek(f"report:{j}") for jobs in JOBS.values() for j in jobs)

        await sim.wait_until(every_report_finished, timeout=120)  # 8 jobs x 8 s max

    return main
