from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from faultbed.cli import load_target, main

if TYPE_CHECKING:
    from pathlib import Path

TOY = "examples/toy/toy_program.py:main"
CRASHY = "examples/crashy_worker/crashy_worker.py:main"


def test_run_save_and_replay(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    artifact = tmp_path / "toy.json"
    assert main(["run", TOY, "--save", str(artifact)]) == 0
    assert artifact.exists()
    assert main(["replay", str(artifact)]) == 0
    assert "reproduced exactly" in capsys.readouterr().out


def test_replay_reports_a_changed_program(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    artifact = tmp_path / "toy.json"
    main(["run", TOY, "--save", str(artifact)])
    assert main(["replay", str(artifact), "--target", CRASHY]) == 2
    assert "did NOT reproduce" in capsys.readouterr().out


def test_check_determinism(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check-determinism", CRASHY, "--runs", "20", "--seed", "3"]) == 0
    assert "deterministic: 20 runs, 1 distinct" in capsys.readouterr().out


def test_failing_run_exits_1(tmp_path: Path) -> None:
    target = tmp_path / "bad.py"
    target.write_text(
        "import asyncio\n"
        "async def main(sim):\n"
        "    await asyncio.sleep(1)\n"
        "    assert False, 'no'\n",
        encoding="utf-8",
    )
    assert main(["run", f"{target}:main"]) == 1


def test_bad_targets_give_clear_errors() -> None:
    with pytest.raises(SystemExit, match="must look like"):
        load_target("no_colon")
    with pytest.raises(SystemExit, match="no such file"):
        load_target("missing.py:main")
    with pytest.raises(SystemExit, match="no attribute"):
        load_target("faultbed.sim:nope")
