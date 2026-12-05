"""Search and shrinking through Hypothesis, with shrink-and-verify (brief §5.9, ADR-0006).

``search(main)`` lets Hypothesis drive every choice of every run. When a run fails,
Hypothesis shrinks the choice sequence. Each failure *signature* (kind + invariant or
exception type) raises its own exception class, so shrinking never wanders to a different
bug. The smallest run with the first failure's signature is replayed from its recorded
choices and must reproduce the same signature and trace hash before it is saved as
``.faultbed/failures/<test>-<hash8>.json`` plus an HTML report.
"""

from __future__ import annotations

import os
import platform
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from faultbed.core.choices import HypothesisChoices
from faultbed.report.html import render
from faultbed.sim import Sim, SimConfig, SimResult

if TYPE_CHECKING:
    from faultbed.core.artifact import Failure
    from faultbed.core.choices import Choice
    from faultbed.sim import Main

DEFAULT_DIR = Path(".faultbed") / "failures"
Signature = tuple[str, str]


def signature(failure: Failure) -> Signature:
    return (failure.kind, failure.invariant or failure.exception_type or "")


def decisions(choices: list[Choice]) -> int:
    """Choices that deviate from the benign default (value != 0); see ADR-0006."""
    return sum(1 for c in choices if c.value)


class SimFailed(AssertionError):
    """Raised inside the Hypothesis property; one subclass per failure signature."""


_classes: dict[Signature, type[SimFailed]] = {}


def _failure_class(sig: Signature) -> type[SimFailed]:
    cls = _classes.get(sig)
    if cls is None:
        safe = re.sub(r"\W+", "_", f"{sig[0]}_{sig[1]}").strip("_")
        cls = _classes[sig] = type(f"SimFailed_{safe}", (SimFailed,), {})
    return cls


@dataclass
class SearchResult:
    test_id: str
    examples: int
    wall_seconds: float
    #: The first failing run, exactly as Hypothesis found it.
    first: SimResult[Any] | None = None
    first_example: int | None = None
    time_to_first: float | None = None
    #: The smallest run with the first failure's signature (after shrinking).
    shrunk: SimResult[Any] | None = None
    verified: bool = False
    #: Examples Hypothesis discarded (overrun, including shrink attempts that ran out of choices).
    discarded: int = 0
    other_signatures: list[Signature] = field(default_factory=list)
    artifact_path: Path | None = None
    report_path: Path | None = None

    @property
    def found(self) -> bool:
        return self.first is not None

    def summary(self) -> str:
        if self.first is None or self.shrunk is None or self.shrunk.failure is None:
            return f"faultbed: {self.test_id}: no failure in {self.examples} examples"
        f = self.shrunk.failure
        what = f"invariant {f.invariant!r} violated" if f.kind == "invariant" else f.kind
        if f.kind == "exception":
            what = f"{f.exception_type} raised"
        lines = [
            f"faultbed: {what} at virtual t={f.virtual_time:.3f}s "
            f"(found at example {self.first_example} after {self.time_to_first:.2f}s)",
            f"  {f.message.splitlines()[0] if f.message else ''}",
            f"  shrunk {decisions(self.first.choices)} decisions -> "
            f"{decisions(self.shrunk.choices)} ({len(self.first.choices)} -> "
            f"{len(self.shrunk.choices)} choices){'' if self.verified else ' [NOT VERIFIED]'}:",
        ]
        for i, c in [(i, c) for i, c in enumerate(self.shrunk.choices) if c.value][:12]:
            lines.append(f"    {i:>4}. {c.kind} = {c.value}/{c.n}")
        if self.artifact_path is not None:
            lines.append(f"  replay:  faultbed replay {self.artifact_path.as_posix()}")
        if self.report_path is not None:
            lines.append(f"  report:  {self.report_path.as_posix()}")
        if self.other_signatures:
            lines.append(f"  other failures seen: {self.other_signatures}")
        return "\n".join(lines)


def _slug(test_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", test_id.split("::")[-1].split(":")[-1])[:80]


def save_failure(
    result: SimResult[Any],
    *,
    test_id: str,
    directory: Path = DEFAULT_DIR,
    target: str | None = None,
    extra: list[tuple[str, str]] | None = None,
) -> tuple[Path, Path]:
    """Write the replay artifact (JSON) and the HTML report; return both paths."""
    directory.mkdir(parents=True, exist_ok=True)
    stem = f"{_slug(test_id)}-{result.trace_hash[:8]}"
    artifact = result.to_artifact(target or test_id)
    json_path = artifact.save(directory / f"{stem}.json")
    html_path = directory / f"{stem}.html"
    summary = [
        ("test", test_id),
        ("virtual time", f"{result.virtual_time:.6f} s"),
        ("choices", str(len(result.choices))),
        ("trace", f"{len(result.trace)} events, hash {result.trace_hash}"),
        ("python", platform.python_version()),
        *(extra or []),
    ]
    html_path.write_text(
        render(
            title=f"faultbed: {test_id}",
            trace=result.trace,
            choices=result.choices,
            failure=result.failure,
            summary=summary,
            replay_command=f"faultbed replay {json_path.as_posix()}",
        ),
        encoding="utf-8",
    )
    return json_path, html_path


def search(
    main: Main[Any],
    *,
    config: SimConfig | None = None,
    max_examples: int = 200,
    derandomize: bool | None = None,
    seed: int | None = None,
    test_id: str = "main",
    target: str | None = None,
    save_dir: Path | None = DEFAULT_DIR,
) -> SearchResult:
    """Search for a failing run with Hypothesis, shrink it, verify it and save it.

    ``derandomize`` defaults to True when the ``CI`` environment variable is set.
    """
    from hypothesis import HealthCheck, Phase, given, settings
    from hypothesis import seed as hypothesis_seed
    from hypothesis import strategies as st
    from hypothesis.errors import Flaky
    from hypothesis.reporting import with_reporter

    if derandomize is None:
        derandomize = bool(os.environ.get("CI"))
    by_signature: dict[Signature, list[SimResult[Any]]] = {}
    state: dict[str, Any] = {"examples": 0, "discarded": 0, "first": None}
    start = time.perf_counter()

    @settings(
        max_examples=max_examples,
        derandomize=derandomize,
        database=None,
        deadline=None,
        suppress_health_check=list(HealthCheck),
        phases=[Phase.explicit, Phase.reuse, Phase.generate, Phase.target, Phase.shrink],
        report_multiple_bugs=False,
        print_blob=False,
    )
    @given(st.data())
    def prop(data: Any) -> None:
        state["examples"] += 1
        choices = HypothesisChoices(data)
        try:
            result = Sim(choices, config).run(main)
        except BaseException:
            if choices.stopped is not None:
                state["discarded"] += 1
            raise
        if result.failure is not None:
            sig = signature(result.failure)
            by_signature.setdefault(sig, []).append(result)
            if state["first"] is None:
                state["first"] = (result, state["examples"], time.perf_counter() - start)
            raise _failure_class(sig)(result.failure.message)

    if seed is not None:
        prop = hypothesis_seed(seed)(prop)
    with with_reporter(lambda *_: None):
        try:
            prop()
        except (SimFailed, Flaky):
            pass
        except BaseExceptionGroup as group:
            if not all(isinstance(e, SimFailed) for e in group.exceptions):
                raise

    out = SearchResult(
        test_id=test_id,
        examples=state["examples"],
        wall_seconds=time.perf_counter() - start,
        discarded=state["discarded"],
    )
    if state["first"] is None:
        return out
    first, first_example, time_to_first = state["first"]
    assert first.failure is not None
    sig = signature(first.failure)
    out.first, out.first_example, out.time_to_first = first, first_example, time_to_first
    out.other_signatures = [s for s in by_signature if s != sig]
    candidates = by_signature[sig]
    shrunk = min(candidates, key=lambda r: (decisions(r.choices), len(r.choices)))
    # Verify: replay the recorded choices; same signature and the same trace.
    replayed = Sim.replay_choices(shrunk.choices, main, config)
    out.verified = (
        replayed.failure is not None
        and signature(replayed.failure) == sig
        and replayed.trace_hash == shrunk.trace_hash
    )
    out.shrunk = shrunk if out.verified else first
    if save_dir is not None:
        out.artifact_path, out.report_path = save_failure(
            out.shrunk,
            test_id=test_id,
            directory=save_dir,
            target=target,
            extra=[
                ("found", f"example {first_example} after {time_to_first:.2f}s"),
                (
                    "shrunk",
                    f"{decisions(first.choices)} -> {decisions(out.shrunk.choices)} decisions"
                    f"{'' if out.verified else ' (shrunk run did not verify; saved the original)'}",
                ),
            ],
        )
    return out
