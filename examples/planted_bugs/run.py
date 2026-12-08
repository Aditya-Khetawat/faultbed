"""Search one planted bug and print what faultbed finds.

    python examples/planted_bugs/run.py                              # list the bugs
    python examples/planted_bugs/run.py crash_after_external_call    # the buggy version
    python examples/planted_bugs/run.py crash_after_external_call --fixed
    python examples/planted_bugs/run.py crash_after_external_call --replay ARTIFACT.json

The buggy version fails with a shrunk, replayable artifact in .faultbed/failures/. The
fixed version passes the same search budget.
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

from faultbed import ReplayArtifact, replay
from faultbed.search import search

HERE = Path(__file__).resolve().parent
BUGS = sorted(p.name for p in HERE.iterdir() if p.is_dir() and not p.name.startswith("_"))


def load(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"planted_{path.parent.name}_{path.stem}", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("bug", nargs="?", choices=BUGS)
    parser.add_argument("--fixed", action="store_true", help="search the fixed version")
    parser.add_argument("--examples", type=int, default=200)
    parser.add_argument("--replay", metavar="ARTIFACT", help="replay a saved failure exactly")
    args = parser.parse_args()
    if args.bug is None:
        print("\n".join(BUGS))
        return 0
    scenario = load(HERE / args.bug / "scenario.py")
    impl = load(HERE / args.bug / ("fixed.py" if args.fixed else "buggy.py"))
    main = scenario.make_main(impl)
    if args.replay:
        artifact = ReplayArtifact.load(args.replay)
        replayed = replay(artifact, main)  # raises ReplayMismatch if the trace differs
        f = replayed.failure
        print(f"reproduced exactly (trace {replayed.trace_hash[:16]}): ", end="")
        print(f"{f.kind} {f.invariant or f.exception_type}: {f.message}" if f else "no failure")
        return 1 if f else 0
    result = search(
        main,
        config=scenario.CONFIG,
        max_examples=args.examples,
        test_id=f"{args.bug}{'_fixed' if args.fixed else ''}",
        target=None,
    )
    print(result.summary())
    if result.artifact_path:
        print(
            f"  replay this run: python {sys.argv[0]} {args.bug} "
            f"--replay {result.artifact_path.as_posix()}"
        )
    return 1 if result.found else 0


if __name__ == "__main__":
    raise SystemExit(main())
