"""faultbed's plugin next to pytest-asyncio, in its strict and auto modes.

The main suite runs with ``-p no:asyncio`` (pyproject.toml); these subprocess runs load
pytest-asyncio the way a user's project would, from its entry point.
"""

from __future__ import annotations

import pytest

pytest_plugins = ["pytester"]
pytest.importorskip("pytest_asyncio")

MIXED = """
import asyncio
import pytest
import pytest_asyncio
import faultbed
from faultbed import LatencyDist, Sim

DELAY = LatencyDist.uniform(0, 1, 11)

async def scenario(sim, *, atomic):
    balance = {"v": 100}

    async def withdraw(amount):
        await asyncio.sleep(sim.choices.latency("arrive", DELAY))
        if atomic:
            balance["v"] -= amount
            return
        current = balance["v"]
        await asyncio.sleep(sim.choices.latency("db", DELAY))
        balance["v"] = current - amount

    await asyncio.gather(withdraw(30), withdraw(50))
    assert balance["v"] == 20, f"lost update: {balance['v']}"

@faultbed.sim_test(examples=50)
async def test_sim_racy(sim: Sim) -> None:
    await scenario(sim, atomic=False)

@faultbed.sim_test(examples=50)
async def test_sim_atomic(sim: Sim) -> None:
    await scenario(sim, atomic=True)

@pytest_asyncio.fixture
async def greeting():
    await asyncio.sleep(0)
    return "hello"

@pytest.mark.asyncio
async def test_plain_asyncio(greeting) -> None:
    loop = asyncio.get_running_loop()
    assert type(loop).__module__.startswith("asyncio")
    await asyncio.sleep(0.01)
    assert greeting == "hello"
"""


@pytest.mark.parametrize("mode", ["strict", "auto"])
def test_sim_tests_and_asyncio_tests_coexist(pytester: pytest.Pytester, mode: str) -> None:
    pytester.makepyfile(test_mixed=MIXED)
    result = pytester.runpytest_subprocess(
        "-p", "no:cacheprovider", "-o", f"asyncio_mode={mode}",
        "-o", "asyncio_default_fixture_loop_scope=function",
    )  # fmt: skip
    result.assert_outcomes(passed=2, failed=1)
    out = result.stdout.str()
    assert "test_sim_racy" in out
    assert "lost update" in out
    assert "shrunk" in out
