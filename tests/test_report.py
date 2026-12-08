"""The HTML failure report: content, linking and escaping, from hand-built traces."""

from __future__ import annotations

import re

from faultbed.core.artifact import Failure
from faultbed.core.choices import Choice
from faultbed.core.trace import Trace
from faultbed.report.html import render


def _trace_with_decision() -> tuple[Trace, list[Choice]]:
    trace = Trace()
    trace.record("choice", t=0.0, choice_kind="sim.seed", n=2**32, value=0)
    trace.record("process.start", t=0.0, process="api-0", incarnation=1, pid=100)
    trace.record("task.create", t=0.0, task="task-1", parent=None, process=None)
    trace.record("choice", t=0.0, choice_kind="webhooks.stripe.duplicate", n=1000, value=500)
    trace.record("fault.webhook_duplicate", t=0.0, source="stripe", event="evt_1")
    trace.record("clock.advance", t=0.001)
    trace.record("io.effect", t=0.001, op="db.execute", process="api-0", error=None)
    trace.record("sim.failure", t=0.001, failure="invariant", invariant="one_charge")
    trace.record("sim.end", t=0.001, ok=False)
    choices = [Choice("sim.seed", 2**32, 0), Choice("webhooks.stripe.duplicate", 1000, 500)]
    return trace, choices


def _failure() -> Failure:
    return Failure(
        kind="invariant",
        message="pi_1 charged 2 times",
        virtual_time=0.001,
        trace_position=8,
        invariant="one_charge",
    )


def _render(**overrides: object) -> str:
    trace, choices = _trace_with_decision()
    kwargs: dict[str, object] = {
        "title": "faultbed: test_x",
        "trace": trace,
        "choices": choices,
        "failure": _failure(),
        "summary": [("test", "test_x")],
        "replay_command": "faultbed replay .faultbed/failures/x.json",
    }
    kwargs.update(overrides)
    return render(**kwargs)  # type: ignore[arg-type]


def test_headline_message_and_replay_command() -> None:
    page = _render()
    assert page.startswith("<!DOCTYPE html>")
    assert "<h1>Invariant <code>one_charge</code> failed</h1>" in page
    assert "pi_1 charged 2 times" in page
    assert "faultbed replay .faultbed/failures/x.json" in page
    assert 'class="failed"' in page


def test_decision_is_listed_and_linked_to_its_trace_event() -> None:
    page = _render()
    assert "<code>webhooks.stripe.duplicate</code> = <b>500</b>" in page
    # seq 3 is the decision's choice event: the list links to its row and its timeline mark.
    assert 'href="#e3" data-seq="3">event #3</a>' in page
    assert "id='e3'" in page
    assert 'class="m c-decision" data-seq="3"' in page


def test_failure_cursor_and_events_after_it_are_marked() -> None:
    page = _render()
    assert 'class="cursor"' in page
    assert re.search(r"<tr id='e8' class='c-other after'", page)
    assert 'event <a href="#e7" data-seq="7">#7</a>' in page


def test_bookkeeping_events_are_in_the_table_but_not_on_the_timeline() -> None:
    page = _render()
    for seq in (0, 2, 5):  # default choice, task.create, clock.advance
        assert re.search(rf"<tr id='e{seq}' class='[^']*noisy", page)
        assert f'data-seq="{seq}"' not in page
    assert "Show 3 task, clock and default-choice events" in page


def test_no_decisions_says_the_default_run_fails() -> None:
    trace, _ = _trace_with_decision()
    page = _render(trace=trace, choices=[Choice("sim.seed", 2**32, 0)])
    assert "None. Every one of the 1 choices took its default (0)" in page


def test_mismatched_choices_are_listed_without_links() -> None:
    page = _render(choices=[Choice("other.kind", 4, 2)])
    assert "<code>other.kind</code> = <b>2</b>" in page
    assert "event #" not in page


def test_passed_run() -> None:
    trace = Trace()
    trace.record("process.start", t=0.0, process="w", incarnation=1, pid=100)
    trace.record("sim.end", t=0.0, ok=True)
    page = _render(trace=trace, choices=[], failure=None, replay_command=None)
    assert "<h1>The run passed</h1>" in page
    assert 'class="cursor"' not in page
    assert "id='replay-cmd'" not in page


def test_exception_headline() -> None:
    failure = Failure(kind="exception", message="boom", exception_type="ValueError")
    assert "<h1>The test raised <code>ValueError</code></h1>" in _render(failure=failure)


def test_untrusted_text_is_escaped() -> None:
    trace = Trace()
    trace.record("io.effect", t=0.0, op="<script>alert(1)</script>", process="<b>p</b>")
    trace.record("sim.failure", t=0.0, failure="exception", exception="X")
    failure = Failure(kind="exception", message="</pre><script>x()</script>", exception_type="X")
    page = _render(trace=trace, choices=[], failure=failure, title="<t>")
    assert "<script>alert" not in page
    assert "<script>x()" not in page
    assert "<b>p</b>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert page.count("<script>") == 1  # only the report's own script


def test_long_trace_scrolls_instead_of_squeezing() -> None:
    trace = Trace()
    for i in range(3000):
        trace.record("io.effect", t=i / 1000, op="db.execute", process=f"w{i % 4}", error=None)
    page = _render(trace=trace, choices=[], failure=None)
    width = int(re.search(r'<svg width="(\d+)"', page).group(1))  # type: ignore[union-attr]
    assert width >= 3000 * 8  # at least 8 px per event
    assert page.count("<tr id='e") == 3000
