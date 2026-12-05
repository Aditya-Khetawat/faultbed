"""Scenario: a checkout charges one order through a payment provider that is sometimes slow."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any

from faultbed import Sim, SimConfig, at_most_once, exactly_once, faults

CONFIG = SimConfig(faults=faults.none())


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
        payments.install(sim)
        sim.invariant(at_most_once("charge:order-1"))
        sim.invariant(exactly_once("charge:order-1"))
        try:
            await impl.charge_order("order-1", 500)
        except Exception:
            pass  # the checkout may give up; the invariants judge what really happened
        await sim.run_until_quiet(max_virtual_time=120)

    return main
