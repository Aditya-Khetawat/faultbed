"""faultbed: run, replay, report, check and lint deterministic simulations.

A TARGET is path/to/file.py:function or package.module:function, naming an
async def main(sim) function or a @faultbed.sim_test. The CLI uses argparse on purpose:
it needs no extra dependencies (ADR-0006).
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import sys
import time
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from faultbed.core.artifact import ReplayArtifact
from faultbed.core.errors import ReplayDivergence, ReplayMismatch
from faultbed.sim import SimResult, check_determinism, replay, simulate


def load_target(target: str) -> Any:
    """Resolve ``file.py:func`` or ``module:func`` to the function object."""
    if ":" not in target:
        raise SystemExit(f"faultbed: target {target!r} must look like path/to/file.py:function")
    location, _, attr = target.rpartition(":")
    if location.endswith(".py"):
        path = Path(location).resolve()
        if not path.is_file():
            raise SystemExit(f"faultbed: no such file: {location}")
        # Like pytest's rootdir handling: the file's directory and the current directory
        # are importable, so test files can import their sibling modules.
        for entry in (str(path.parent), str(Path.cwd())):
            if entry not in sys.path:
                sys.path.insert(0, entry)
        # Import under the file's own name, as pytest and a plain import would: libraries
        # put __module__ into names the trace records (task and job names), so another
        # name would change the trace hash. Fall back only if that name is taken.
        name = path.stem
        existing = sys.modules.get(name)
        if existing is not None and _module_path(existing) == path:
            module = existing
        else:
            if existing is not None or not name.isidentifier():
                name = f"_faultbed_target_{path.stem}"
            spec = importlib.util.spec_from_file_location(name, path)
            if spec is None or spec.loader is None:
                raise SystemExit(f"faultbed: cannot import {location}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
    else:
        module = importlib.import_module(location)
    try:
        obj = getattr(module, attr)
    except AttributeError:
        raise SystemExit(f"faultbed: {location} has no attribute {attr!r}") from None
    return _as_main(obj, target)


def _module_path(module: Any) -> Path | None:
    file = getattr(module, "__file__", None)
    return Path(file).resolve() if file else None


def _as_main(obj: Any, target: str) -> Any:
    """A ``@sim_test`` function stands for its async body (if it needs no fixtures)."""
    spec = getattr(obj, "__faultbed__", None)
    if spec is None:
        return obj
    if spec.fixtures:
        raise SystemExit(
            f"faultbed: {target} uses pytest fixtures {list(spec.fixtures)}; replay it inside "
            f"pytest instead: pytest --faultbed-replay ARTIFACT"
        )
    return spec.fn


def _describe(result: SimResult[Any]) -> str:
    if result.failure is None:
        return f"ok at virtual t={result.virtual_time:.6f}s"
    f = result.failure
    return (
        f"FAILED ({f.kind}: {f.invariant or f.exception_type}) at virtual t={f.virtual_time:.6f}s, "
        f"trace position {f.trace_position}: {f.message}"
    )


def cmd_run(args: argparse.Namespace) -> int:
    main = load_target(args.target)
    result = simulate(main, seed=args.seed)
    print(f"faultbed: {args.target} seed {args.seed}: {_describe(result)}")
    print(
        f"  {len(result.choices)} choices, trace {len(result.trace)} events, "
        f"hash {result.trace_hash}"
    )
    if args.save:
        path = result.to_artifact(args.target).save(args.save)
        print(f"  replay: faultbed replay {path}")
    return 0 if result.ok else 1


def check_artifact_target(target: str, root: Path) -> str:
    """Vet a target that came from an artifact file rather than from the user.

    Artifacts are shared (bug reports), so their ``test_id`` is untrusted input: loading it
    executes code. A file target must be a relative path that stays inside ``root``; a
    module target must name an already-importable module. Anything else needs --target.
    """
    location, sep, attr = target.rpartition(":")
    if not sep or not attr.isidentifier():
        raise SystemExit(f"faultbed: artifact target {target!r} is not file.py:function")
    if location.endswith(".py"):
        # Judge the path by both Windows and POSIX rules, whatever this machine is.
        win, posix = PureWindowsPath(location), PurePosixPath(location)
        if win.is_absolute() or win.drive or posix.is_absolute() or ".." in win.parts:
            raise SystemExit(
                f"faultbed: refusing artifact target {target!r}: it must be a relative path "
                "inside the current directory. Pass --target explicitly to override."
            )
        if not (root / location).resolve().is_relative_to(root.resolve()):
            raise SystemExit(f"faultbed: refusing artifact target {target!r} outside {root}")
    elif not all(part.isidentifier() for part in location.split(".")):
        raise SystemExit(f"faultbed: artifact target {target!r} is not a module path")
    return target


def cmd_replay(args: argparse.Namespace) -> int:
    artifact = ReplayArtifact.load(args.artifact)
    if args.target:
        target = args.target
    else:
        target = check_artifact_target(artifact.test_id, Path.cwd())
        print(f"faultbed: loading target {target} named by the artifact")
    main = load_target(target)
    try:
        result = replay(artifact, main)
    except (ReplayMismatch, ReplayDivergence) as exc:
        print(f"faultbed: replay of {args.artifact} did NOT reproduce: {exc}")
        return 2
    print(f"faultbed: replay of {args.artifact} reproduced exactly: {_describe(result)}")
    if args.events:
        for line in result.trace.lines():
            print(line)
    return 0


def cmd_check_determinism(args: argparse.Namespace) -> int:
    main = load_target(args.target)
    start = time.perf_counter()
    report = check_determinism(main, runs=args.runs, seed=args.seed)
    elapsed = time.perf_counter() - start
    verdict = "deterministic" if report.ok else "NOT deterministic"
    print(
        f"faultbed: {args.target}: {verdict}: {report.runs} runs, "
        f"{report.distinct_hashes} distinct trace hash(es), "
        f"replay {'matches' if report.replay_matches else 'DIFFERS'} ({elapsed:.1f}s)"
    )
    for digest, count in report.hashes.most_common(5):
        print(f"  {count:>7} x {digest}")
    return 0 if report.ok else 1


def cmd_lint(args: argparse.Namespace) -> int:
    from faultbed.lint.checker import check_paths, to_json

    findings = check_paths(args.paths)
    if args.json:
        print(to_json(findings))
    else:
        for finding in findings:
            print(finding)
        print(f"faultbed lint: {len(findings)} finding(s)")
    return 1 if findings else 0


def cmd_report(args: argparse.Namespace) -> int:
    from faultbed.search import save_failure

    artifact = ReplayArtifact.load(args.artifact)
    target = args.target or check_artifact_target(artifact.test_id, Path.cwd())
    main = load_target(target)
    try:
        result = replay(artifact, main)
    except (ReplayMismatch, ReplayDivergence) as exc:
        print(f"faultbed: cannot build a report: the replay did NOT reproduce: {exc}")
        return 2
    out_dir = Path(args.out).parent if args.out else Path(args.artifact).parent
    _json_path, html_path = save_failure(result, test_id=artifact.test_id, directory=out_dir)
    if args.out:
        html_path = html_path.replace(args.out)
    print(f"faultbed: report written to {html_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="faultbed", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="run a target once")
    run.add_argument("target")
    run.add_argument("--seed", type=int, default=0)
    run.add_argument("--save", metavar="PATH", help="save a replay artifact")
    run.set_defaults(func=cmd_run)

    rep = sub.add_parser("replay", help="replay an artifact and verify the trace hash")
    rep.add_argument("artifact")
    rep.add_argument("--target", help="override the artifact's test id")
    rep.add_argument("--events", action="store_true", help="print the trace")
    rep.set_defaults(func=cmd_replay)

    chk = sub.add_parser("check-determinism", help="rerun with the same seed; hashes must match")
    chk.add_argument("target")
    chk.add_argument("--runs", type=int, default=100)
    chk.add_argument("--seed", type=int, default=0)
    chk.set_defaults(func=cmd_check_determinism)

    lint = sub.add_parser("lint", help="flag sources of nondeterminism in Python files")
    lint.add_argument("paths", nargs="+")
    lint.add_argument("--json", action="store_true", help="machine-readable output")
    lint.set_defaults(func=cmd_lint)

    rpt = sub.add_parser("report", help="replay an artifact and write its HTML report")
    rpt.add_argument("artifact")
    rpt.add_argument("--target", help="override the artifact's test id")
    rpt.add_argument("-o", "--out", help="HTML file to write (default: next to the artifact)")
    rpt.set_defaults(func=cmd_report)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
