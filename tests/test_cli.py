from __future__ import annotations

import sys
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


def test_file_targets_import_under_their_own_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Libraries put __module__ into names the trace records (task names, job names), so the
    # CLI must import a file under the name pytest and a plain import would give it.
    target = tmp_path / "fb_named_module.py"
    target.write_text("async def main(sim):\n    return __name__\n", encoding="utf-8")
    monkeypatch.delitem(sys.modules, "fb_named_module", raising=False)
    fn = load_target(f"{target}:main")
    assert fn.__module__ == "fb_named_module"
    monkeypatch.delitem(sys.modules, "fb_named_module")

    # A different module already holds the name: keep it, import the file apart.
    clash = tmp_path / "json.py"
    clash.write_text("async def main(sim):\n    return 1\n", encoding="utf-8")
    import json

    fn = load_target(f"{clash}:main")
    assert fn.__module__ == "_faultbed_target_json"
    assert sys.modules["json"] is json


def test_bad_targets_give_clear_errors() -> None:
    with pytest.raises(SystemExit, match="must look like"):
        load_target("no_colon")
    with pytest.raises(SystemExit, match="no such file"):
        load_target("missing.py:main")
    with pytest.raises(SystemExit, match="no attribute"):
        load_target("faultbed.sim:nope")


@pytest.mark.parametrize(
    "target",
    [
        "/etc/evil.py:main",
        "../outside.py:main",
        "C:/x/evil.py:main",
        "a/../../b.py:main",
        "x.py:1bad",
    ],
)
def test_artifact_targets_outside_the_project_are_refused(target: str, tmp_path: Path) -> None:
    from faultbed.cli import check_artifact_target

    with pytest.raises(SystemExit, match=r"refusing|not file|not a module"):
        check_artifact_target(target, tmp_path)


def test_artifact_targets_inside_the_project_are_allowed(tmp_path: Path) -> None:
    from faultbed.cli import check_artifact_target

    assert check_artifact_target("examples/x.py:main", tmp_path) == "examples/x.py:main"
    assert check_artifact_target("pkg.mod:main", tmp_path) == "pkg.mod:main"


def test_replay_forces_guards_on_even_if_the_artifact_disables_them() -> None:
    import asyncio

    from faultbed import SimConfig, replay, simulate

    async def main(sim: object) -> None:
        import time

        await asyncio.sleep(0)
        time.sleep(0.001)

    art = simulate(main, config=SimConfig(guards=False)).to_artifact("t")
    assert art.config["guards"] is False
    with pytest.raises(Exception, match="trace hash"):
        replay(art, main)  # guards on: time.sleep now fails, so the trace differs
