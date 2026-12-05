"""Command line: ``faultbed run | replay | check-determinism``.

A TARGET is ``path/to/file.py:function`` or ``package.module:function``, naming an
``async def main(sim)`` function. (The M3 CLI will move to typer as an optional extra; this
argparse version keeps the core dependency-free.)
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import sys
import time
from pathlib import Path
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
        return getattr(module, attr)
    except AttributeError:
        raise SystemExit(f"faultbed: {location} has no attribute {attr!r}") from None


def _describe(result: SimResult[Any]) -> str:
    if result.failure is None:
        return f"ok at virtual t={result.virtual_time:.6f}s"
    f = result.failure
    return (
        f"FAILED ({f.kind}: {f.exception_type}) at virtual t={f.virtual_time:.6f}s, "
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


def cmd_replay(args: argparse.Namespace) -> int:
    artifact = ReplayArtifact.load(args.artifact)
    target = args.target or artifact.test_id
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
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
