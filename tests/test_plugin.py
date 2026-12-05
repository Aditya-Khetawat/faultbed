"""The @sim_test decorator and pytest plugin, exercised in subprocess pytest runs."""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pytest

pytest_plugins = ["pytester"]

LOST_UPDATE = """
import asyncio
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

@faultbed.sim_test(examples=100)
async def test_racy(sim: Sim) -> None:
    await scenario(sim, atomic=False)

@faultbed.sim_test(examples=100)
async def test_atomic(sim: Sim) -> None:
    await scenario(sim, atomic=True)

@faultbed.sim_test(seeds=50)
async def test_racy_sweep(sim: Sim) -> None:
    await scenario(sim, atomic=False)

@faultbed.sim_test(examples=20)
async def test_with_fixture(sim: Sim, tmp_path) -> None:
    assert tmp_path.exists()
    await asyncio.sleep(1)
"""


def test_sim_tests_pass_fail_shrink_and_save(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(test_bank=LOST_UPDATE)
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(passed=2, failed=2)
    out = result.stdout.str()
    assert "AssertionError raised at virtual" in out
    assert "shrunk" in out
    assert "faultbed replay .faultbed/failures/" in out
    assert "seed sweeps do not shrink" in out
    failures = sorted((pytester.path / ".faultbed" / "failures").glob("*.json"))
    assert len(failures) == 2
    assert len(list((pytester.path / ".faultbed" / "failures").glob("*.html"))) == 2
    doc = json.loads(failures[0].read_text(encoding="utf-8"))
    assert doc["test_id"].startswith("test_bank.py:test_racy")


def test_saved_artifact_replays_via_cli_and_pytest(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(test_bank=LOST_UPDATE)
    pytester.runpytest_subprocess("-p", "no:cacheprovider", "-k", "test_racy and not sweep")
    (artifact,) = (pytester.path / ".faultbed" / "failures").glob("*.json")
    rel = artifact.relative_to(pytester.path).as_posix()

    # The CLI through this interpreter (its script may not be on PATH in every environment).
    cli = pytester.run(sys.executable, "-m", "faultbed", "replay", rel)
    assert cli.ret == 0, cli.stdout.str()
    assert "reproduced exactly" in cli.stdout.str()

    again = pytester.runpytest_subprocess(
        "-p", "no:cacheprovider", "-k", "test_racy and not sweep", f"--faultbed-replay={rel}"
    )
    again.assert_outcomes(failed=1)
    assert "replay of" in again.stdout.str()
    assert "reproduced the failure" in again.stdout.str()


def test_options_override_examples_and_disable_saving(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(test_bank=LOST_UPDATE)
    result = pytester.runpytest_subprocess(
        "-p", "no:cacheprovider", "-k", "atomic", "--faultbed-examples=5", "--faultbed-no-save"
    )
    result.assert_outcomes(passed=1)
    assert not (pytester.path / ".faultbed").exists()


def test_decorator_rejects_bad_tests() -> None:
    import pytest

    import faultbed

    with pytest.raises(TypeError, match="async def"):
        faultbed.sim_test(lambda sim: None)  # type: ignore[arg-type]

    async def no_sim(x: object) -> None: ...

    with pytest.raises(TypeError, match="first parameter"):
        faultbed.sim_test(no_sim)
