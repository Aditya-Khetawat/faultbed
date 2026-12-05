"""Scenario: a billing worker charges two pending orders; it may crash at any I/O boundary."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any

from faultbed import Sim, SimConfig, at_most_once
from faultbed.faults import DbFaults, Faults, HttpFaults

CONFIG = SimConfig(
    faults=Faults(
        db=DbFaults(crash_before_effect=0.05, crash_after_effect=0.05),
        http=HttpFaults(crash_after_effect=0.1),
    )
)


def _payments() -> ModuleType:
    path = Path(__file__).resolve().parent.parent / "_fake_payments.py"
    spec = importlib.util.spec_from_file_location("_fake_payments", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_main(impl: ModuleType) -> Any:
    payments = _payments()

    async def main(sim: Sim) -> None:
        sim.db.executescript(impl.SCHEMA)
        payments.install(sim)
        for order in ("order-1", "order-2"):
            sim.invariant(at_most_once(f"charge:{order}"))
        sim.process("billing-worker", impl.make_worker(sim))

        def all_paid() -> bool:
            return sim.db.count("orders", status="pending") == 0

        await sim.wait_until(all_paid, timeout=300)

    return main
