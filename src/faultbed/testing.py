"""``@faultbed.sim_test``: turn ``async def test_x(sim, ...)`` into a pytest test.

    @faultbed.sim_test(examples=200, faults=faultbed.faults.webhooks(duplicate=0.2))
    async def test_no_double_charge(sim: faultbed.Sim) -> None:
        ...

By default the test runs a Hypothesis search (``examples`` runs, shrinking any failure);
``seeds=N`` runs a plain seed sweep instead. On failure the test fails with a summary and
the paths of the replay artifact and the HTML report. Other pytest fixtures may be
requested after ``sim``; they are created once per test, outside the simulation.

pytest options (from the plugin): ``--faultbed-examples N``, ``--faultbed-derandomize``,
``--faultbed-dir PATH``, ``--faultbed-no-save``, ``--faultbed-replay ARTIFACT``.
"""

from __future__ import annotations

import dataclasses
import inspect
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from faultbed.core.artifact import ReplayArtifact
from faultbed.search import DEFAULT_DIR, decisions, save_failure, search
from faultbed.sim import SimConfig, replay, sweep

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from faultbed.faults import Faults
    from faultbed.sim import Sim

#: Set by the pytest plugin from the command line.
OPTIONS: dict[str, Any] = {}


class SimulationFailure(AssertionError):
    """A simulated run violated an invariant, failed liveness, or raised."""


@dataclass(frozen=True)
class SimTestSpec:
    fn: Callable[..., Awaitable[Any]]
    config: SimConfig
    examples: int
    seeds: int | None
    derandomize: bool | None
    save: bool
    fixtures: tuple[str, ...]
    target: str


def _target(fn: Callable[..., Any]) -> str:
    try:
        path = Path(inspect.getfile(fn)).resolve()
        location = path.relative_to(Path.cwd().resolve()).as_posix()
    except (TypeError, ValueError):
        location = fn.__module__
    return f"{location}:{fn.__name__}"


def sim_test(
    fn: Callable[..., Awaitable[Any]] | None = None,
    *,
    examples: int = 200,
    seeds: int | None = None,
    faults: Faults | None = None,
    config: SimConfig | None = None,
    derandomize: bool | None = None,
    save: bool = True,
) -> Any:
    """Turn ``async def test_x(sim, ...)`` into a pytest test that searches for a failure.

    The test body gets a fresh :class:`Sim` and runs in virtual time. Further parameters are
    ordinary pytest fixtures. By default Hypothesis drives the choices for ``examples`` runs;
    a failure is shrunk to its smallest version, verified by replay, and saved under
    ``.faultbed/failures/`` as a replay artifact and an HTML report (unless ``save`` is false).

    Args:
        examples: Hypothesis examples to try (``--faultbed-examples`` overrides it).
        seeds: Run seeds ``0..seeds-1`` in order instead of a Hypothesis search. Faster to
            start, but the failure is not shrunk.
        faults: Fault rates for the simulated infrastructure, for example
            ``faults.webhooks()``. Shorthand for ``config=SimConfig(faults=...)``.
        config: Full simulation settings.
        derandomize: Make the search itself reproducible (``--faultbed-derandomize``).
        save: Write the artifact and report when a failure is found.

    Use it bare (``@sim_test``) or with arguments (``@sim_test(examples=500)``).
    """

    def decorate(fn: Callable[..., Awaitable[Any]]) -> Callable[..., None]:
        if not inspect.iscoroutinefunction(fn):
            raise TypeError(f"@sim_test needs an async def test, got {fn!r}")
        params = list(inspect.signature(fn).parameters.values())
        if not params or params[0].name != "sim":
            raise TypeError(f"{fn.__name__}: the first parameter of a @sim_test must be `sim`")
        fixture_params = params[1:]
        cfg = config or SimConfig()
        if faults is not None:
            cfg = dataclasses.replace(cfg, faults=faults)
        spec = SimTestSpec(
            fn=fn,
            config=cfg,
            examples=examples,
            seeds=seeds,
            derandomize=derandomize,
            save=save,
            fixtures=tuple(p.name for p in fixture_params),
            target=_target(fn),
        )
        needs_request = "request" not in spec.fixtures

        def wrapper(**kwargs: Any) -> None:
            __tracebackhide__ = True
            request = kwargs.pop("request") if needs_request else kwargs.get("request")
            test_id = request.node.nodeid if request is not None else spec.target
            _run(spec, test_id, kwargs)

        wrapper_params = list(fixture_params)
        if needs_request:
            wrapper_params.append(inspect.Parameter("request", inspect.Parameter.KEYWORD_ONLY))
        wrapper.__signature__ = inspect.Signature(wrapper_params)  # type: ignore[attr-defined]
        # Copy identity by hand: functools.wraps would set __wrapped__, and pytest would
        # then read the async signature (with its `sim` parameter) instead of ours.
        for attr in ("__name__", "__qualname__", "__module__", "__doc__"):
            setattr(wrapper, attr, getattr(fn, attr))
        wrapper.__faultbed__ = spec  # type: ignore[attr-defined]
        return wrapper

    return decorate(fn) if fn is not None else decorate


def _run(spec: SimTestSpec, test_id: str, fixtures: dict[str, Any]) -> None:
    __tracebackhide__ = True

    async def main(sim: Sim) -> Any:
        return await spec.fn(sim, **fixtures)

    save_dir = Path(OPTIONS.get("dir") or DEFAULT_DIR)
    save = spec.save and not OPTIONS.get("no_save", False)

    artifact_path = OPTIONS.get("replay")
    if artifact_path:
        artifact = ReplayArtifact.load(artifact_path)
        if artifact.test_id in (spec.target, test_id):
            result = replay(artifact, main)  # raises ReplayMismatch if the trace differs
            if result.failure is not None:
                raise SimulationFailure(
                    f"faultbed: replay of {artifact_path} reproduced the failure:\n"
                    f"  {result.failure.kind}: "
                    f"{result.failure.invariant or result.failure.exception_type}"
                    f" at virtual t={result.failure.virtual_time:.3f}s\n  {result.failure.message}"
                )
            return

    if spec.seeds is not None:
        found = sweep(main, seeds=spec.seeds, config=spec.config)
        if found.first_failure is None:
            return
        failing = found.first_failure
        assert failing.failure is not None
        lines = [
            f"faultbed: {failing.failure.kind} "
            f"{failing.failure.invariant or failing.failure.exception_type or ''} at virtual "
            f"t={failing.failure.virtual_time:.3f}s (seed {found.failing_seed}, "
            f"{found.runs} runs, {found.wall_seconds:.2f}s; seed sweeps do not shrink)",
            f"  {failing.failure.message.splitlines()[0] if failing.failure.message else ''}",
            f"  {decisions(failing.choices)} decisions in {len(failing.choices)} choices",
        ]
        if save:
            json_path, html_path = save_failure(
                failing, test_id=test_id, directory=save_dir, target=spec.target
            )
            lines += [
                f"  replay:  faultbed replay {json_path.as_posix()}",
                f"  report:  {html_path.as_posix()}",
            ]
        raise SimulationFailure("\n".join(lines))

    searched = search(
        main,
        config=spec.config,
        max_examples=int(OPTIONS.get("examples") or spec.examples),
        derandomize=True if OPTIONS.get("derandomize") else spec.derandomize,
        test_id=test_id,
        target=spec.target,
        save_dir=save_dir if save else None,
    )
    if searched.found:
        raise SimulationFailure(searched.summary())
